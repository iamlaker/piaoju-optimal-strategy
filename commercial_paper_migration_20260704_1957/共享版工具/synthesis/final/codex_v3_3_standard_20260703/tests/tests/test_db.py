import sqlite3
import tempfile
from datetime import date
from pathlib import Path
import unittest

from bill_agent.db import BillDatabase, PurchaseOrder, SaleOrder
from bill_agent.domain import Bill, BillType, LifecycleStatus, Source


def make_bill() -> Bill:
    return Bill(
        bill_id="B001",
        project_code=12601,
        source=Source.TRANSFER,
        bill_type=BillType.SILVER,
        face_value=1_000_000,
        remaining_face_value=1_000_000,
        buy_rate=0.02,
        buy_date=date(2026, 6, 1),
        issue_date=None,
        contractual_maturity_date=date(2026, 9, 6),
        adjusted_maturity_date=date(2026, 9, 7),
    )


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = BillDatabase(Path(self.temp_dir.name) / "bills.sqlite")
        self.db.initialize()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_partial_sale_preserves_remaining_holding(self):
        self.db.insert_bill(make_bill())
        result = self.db.sell_bill(
            bill_id="B001",
            decision_date=date(2026, 7, 1),
            amount=250_000,
            market_rate=0.015,
            realized_pnl=1_000,
        )
        self.assertEqual(result.remaining_face_value, 750_000)
        self.assertIs(result.status, LifecycleStatus.HOLDING)

    def test_full_sale_remains_off_balance_until_adjusted_maturity(self):
        self.db.insert_bill(make_bill())
        sale = self.db.sell_bill(
            bill_id="B001",
            decision_date=date(2026, 7, 1),
            amount=1_000_000,
            market_rate=0.015,
            realized_pnl=10_000,
        )
        self.assertIs(sale.status, LifecycleStatus.SOLD_OUTSTANDING)

        count, matured_held = self.db.mature_due(date(2026, 9, 7))
        self.assertEqual(count, 1)
        self.assertEqual(matured_held, 0)

        connection = self.db.connect()
        try:
            row = connection.execute(
                "SELECT status FROM bills WHERE id='B001'"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["status"], LifecycleStatus.MATURED_AFTER_SALE.value)

    def test_oversell_is_rejected_transactionally(self):
        self.db.insert_bill(make_bill())
        with self.assertRaisesRegex(ValueError, "超过剩余面值"):
            self.db.sell_bill(
                bill_id="B001",
                decision_date=date(2026, 7, 1),
                amount=1_000_000.01,
                market_rate=0.015,
                realized_pnl=0,
            )

        connection = self.db.connect()
        try:
            trade_count = connection.execute(
                "SELECT COUNT(*) FROM trades"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(trade_count, 0)

    def test_project_code_12606_is_rejected(self):
        connection = self.db.connect()
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO bills (
                        id, project_code, source, bill_type,
                        face_value_cents, remaining_face_value_cents, buy_rate,
                        buy_date, contractual_maturity_date,
                        adjusted_maturity_date
                    ) VALUES ('bad',12606,'direct','commercial',100,100,0.01,
                              '2026-01-01','2026-02-01','2026-02-02')
                    """
                )
        finally:
            connection.close()

    def test_migration_backfills_default_bill_weight_for_legacy_db(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE bills (
                    id TEXT PRIMARY KEY,
                    project_code INTEGER,
                    source TEXT,
                    bill_type TEXT,
                    face_value_cents INTEGER,
                    remaining_face_value_cents INTEGER,
                    buy_rate REAL,
                    buy_date TEXT,
                    issue_date TEXT,
                    contractual_maturity_date TEXT,
                    adjusted_maturity_date TEXT,
                    is_key_sector INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'holding'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO bills (
                    id, project_code, source, bill_type,
                    face_value_cents, remaining_face_value_cents, buy_rate,
                    buy_date, contractual_maturity_date,
                    adjusted_maturity_date
                ) VALUES ('legacy-commercial-transfer',12602,'transfer',
                          'commercial',100,100,0.02,'2025-01-01',
                          '2025-03-01','2025-03-03')
                """
            )
            connection.commit()
        finally:
            connection.close()

        BillDatabase(legacy_path).initialize()
        connection = sqlite3.connect(legacy_path)
        try:
            weight = connection.execute(
                "SELECT bill_weight FROM bills WHERE id='legacy-commercial-transfer'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(weight, 0.40)

    def test_migration_repairs_all_zero_legacy_bill_weight(self):
        legacy_path = Path(self.temp_dir.name) / "legacy-zero-weight.sqlite"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE bills (
                    id TEXT PRIMARY KEY,
                    project_code INTEGER,
                    source TEXT,
                    bill_type TEXT,
                    face_value_cents INTEGER,
                    remaining_face_value_cents INTEGER,
                    buy_rate REAL,
                    buy_date TEXT,
                    issue_date TEXT,
                    contractual_maturity_date TEXT,
                    adjusted_maturity_date TEXT,
                    is_key_sector INTEGER DEFAULT 0,
                    bill_weight REAL NOT NULL DEFAULT 0.0,
                    status TEXT DEFAULT 'holding'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO bills (
                    id, project_code, source, bill_type,
                    face_value_cents, remaining_face_value_cents, buy_rate,
                    buy_date, contractual_maturity_date,
                    adjusted_maturity_date, bill_weight
                ) VALUES ('legacy-zero',12502,'direct','commercial',
                          100,100,0.02,'2025-01-01',
                          '2025-03-01','2025-03-03',0.0)
                """
            )
            connection.commit()
        finally:
            connection.close()

        BillDatabase(legacy_path).initialize()
        connection = sqlite3.connect(legacy_path)
        try:
            weight = connection.execute(
                "SELECT bill_weight FROM bills WHERE id='legacy-zero'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(weight, 1.00)

    def test_execution_batch_rolls_back_everything_on_late_failure(self):
        bill = make_bill()
        self.db.insert_bill(bill)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute_batch(
                sales=[
                    SaleOrder(
                        bill_id="B001",
                        decision_date=date(2026, 7, 1),
                        amount=100_000,
                        market_rate=0.015,
                        realized_pnl=100,
                    )
                ],
                purchases=[
                    PurchaseOrder(
                        bill=bill,
                        market_rate=0.02,
                    )
                ],
            )
        connection = self.db.connect()
        try:
            row = connection.execute(
                """
                SELECT remaining_face_value_cents, status
                FROM bills WHERE id='B001'
                """
            ).fetchone()
            trades = connection.execute(
                "SELECT COUNT(*) FROM trades"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(row["remaining_face_value_cents"], 100_000_000)
        self.assertEqual(row["status"], "holding")
        self.assertEqual(trades, 0)

    def test_purchase_can_be_sold_in_same_atomic_batch(self):
        bill = make_bill()
        self.db.execute_batch(
            purchases=[PurchaseOrder(bill=bill, market_rate=0.02)],
            sales=[
                SaleOrder(
                    bill_id=bill.bill_id,
                    decision_date=bill.buy_date,
                    amount=400_000,
                    market_rate=0.019,
                    realized_pnl=0,
                )
            ],
        )
        connection = self.db.connect()
        try:
            row = connection.execute(
                """
                SELECT remaining_face_value_cents, status
                FROM bills WHERE id='B001'
                """
            ).fetchone()
            types = [
                value[0]
                for value in connection.execute(
                    "SELECT trade_type FROM trades ORDER BY id"
                ).fetchall()
            ]
        finally:
            connection.close()
        self.assertEqual(row["remaining_face_value_cents"], 60_000_000)
        self.assertEqual(row["status"], "holding")
        self.assertEqual(types, ["buy", "sell"])

    def test_actual_balance_import_keeps_debit_credit_and_balance(self):
        self.db.upsert_actual_daily_balances(
            [
                (
                    date(2024, 12, 31),
                    12501,
                    44_842_200_000,
                    12_000_000,
                    8_000_000,
                    "actual.xlsx",
                )
            ]
        )
        connection = self.db.connect()
        try:
            row = connection.execute(
                """
                SELECT closing_balance_cents,
                       debit_amount_cents, credit_amount_cents
                FROM actual_daily_balances
                """
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["closing_balance_cents"], 4_484_220_000_000)
        self.assertEqual(row["debit_amount_cents"], 1_200_000_000)
        self.assertEqual(row["credit_amount_cents"], 800_000_000)

    def test_portfolio_snapshot_records_balance_and_rwa_by_type(self):
        self.db.insert_bill(make_bill())
        self.db.sell_bill(
            bill_id="B001",
            decision_date=date(2026, 7, 1),
            amount=250_000,
            market_rate=0.015,
            realized_pnl=0,
        )
        self.db.record_portfolio_snapshot(date(2026, 7, 1))
        connection = self.db.connect()
        try:
            row = connection.execute(
                """
                SELECT holding_amount_cents, on_balance_rwa_cents,
                       off_balance_rwa_cents
                FROM daily_snapshots
                WHERE snapshot_date='2026-07-01'
                  AND dimension_key='bill_type:silver'
                """
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row["holding_amount_cents"], 75_000_000)
        self.assertEqual(row["on_balance_rwa_cents"], 30_000_000)
        self.assertEqual(row["off_balance_rwa_cents"], 2_000_000)

    def test_solver_plan_records_future_operations_and_margins(self):
        self.db.record_solver_plan(
            decision_date=date(2026, 6, 1),
            buys={(date(2026, 6, 2), "ACTIVE|2026-06-02|1M"): 1_000_000},
            sells={(date(2026, 6, 3), "direct|silver|0.020000|2026-07-01|0"): 500_000},
            holdings={(date(2026, 6, 3), "g1"): 2_000_000},
            cash={date(2026, 6, 3): 300_000},
            constraint_margins={
                "C1@2026-06-03": 10_000,
                "C8:g1@2026-06-03": 0,
            },
            shadow_prices={"C1@2026-06-03": 0.25},
        )
        connection = self.db.connect()
        try:
            operations = connection.execute(
                "SELECT COUNT(*) FROM planned_operations"
            ).fetchone()[0]
            c8 = connection.execute(
                """
                SELECT constraint_name, item_key, margin_cents
                FROM planned_constraint_margins
                WHERE constraint_name='C8'
                """
            ).fetchone()
            c1 = connection.execute(
                """
                SELECT shadow_price FROM planned_constraint_margins
                WHERE constraint_name='C1'
                """
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(operations, 4)
        self.assertEqual(c8["item_key"], "g1")
        self.assertEqual(c8["margin_cents"], 0)
        self.assertEqual(c1["shadow_price"], 0.25)


if __name__ == "__main__":
    unittest.main()
