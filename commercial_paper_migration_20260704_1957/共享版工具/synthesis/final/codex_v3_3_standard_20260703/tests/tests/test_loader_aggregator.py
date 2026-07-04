import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import Workbook

from bill_agent.aggregator import (
    RATE_BUCKET_WIDTH,
    aggregate_holdings,
    rate_bucket_low,
)
from bill_agent.calendar import BusinessCalendar
from bill_agent.db import BillDatabase
from bill_agent.loader import ExcelDataLoader


class LoaderAggregatorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.db = BillDatabase(root / "bills.sqlite")
        self.db.initialize()
        self.loader = ExcelDataLoader(
            self.db,
            BusinessCalendar.from_dates([date(2026, 10, 1)]),
            batch_size=2,
        )
        self.root = root

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_initial_holding_maps_12506_and_leaves_issue_date_null(self):
        path = self.root / "initial.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(
            [
                "数据日期",
                " 科目",
                " 借据余额",
                " 账面余额折人民币",
                " 公允价值变动",
                " 借据当前执行利率/费率",
                " 原始起息日期",
                " 借据到期日",
            ]
        )
        sheet.append(
            [
                date(2024, 12, 31),
                12506,
                1_000_000,
                1_000_000,
                0,
                2.0,
                date(2024, 12, 1),
                date(2025, 2, 1),
            ]
        )
        workbook.save(path)

        report = self.loader.load_initial_holdings(path)
        self.assertEqual(report.inserted_rows, 1)
        repeated = self.loader.load_initial_holdings(path)
        self.assertEqual(repeated.inserted_rows, 0)
        self.assertEqual(repeated.skipped_existing_rows, 1)
        connection = self.db.connect()
        try:
            row = connection.execute("SELECT * FROM bills").fetchone()
        finally:
            connection.close()
        self.assertEqual(row["project_code"], 12506)
        self.assertEqual(row["bill_type"], "commercial")
        self.assertIsNone(row["issue_date"])
        self.assertEqual(row["buy_rate"], 0.02)

    def test_transfer_rate_extreme_zero_is_preserved(self):
        path = self.root / "rates.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append([None, "ON\n转贴", "1M"])
        sheet.append([date(2026, 4, 29), 0.015, 0.0001])
        workbook.save(path)

        self.loader.load_transfer_rates(path)
        connection = self.db.connect()
        try:
            value = connection.execute(
                """
                SELECT rate_value FROM rates
                WHERE rate_date='2026-04-29'
                  AND rate_type='TRANSFER' AND tenor='1M'
                """
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(value, 0.0001)

    def test_six_dimension_aggregation_uses_adjusted_maturity_month(self):
        initial_path = self.root / "initial.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(
            [
                "数据日期",
                "科目",
                "借据余额",
                "账面余额折人民币",
                "公允价值变动",
                "借据当前执行利率/费率",
                "原始起息日期",
                "借据到期日",
            ]
        )
        for amount in (1_000_000, 2_000_000):
            sheet.append(
                [
                    date(2024, 12, 31),
                    12601,
                    amount,
                    amount,
                    0,
                    1.5,
                    date(2024, 12, 1),
                    date(2025, 3, 31),
                ]
            )
        workbook.save(initial_path)
        self.loader.load_initial_holdings(initial_path)

        connection = self.db.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM bills WHERE status='holding'"
            ).fetchall()
        finally:
            connection.close()
        groups = aggregate_holdings(rows, date(2025, 1, 15))
        self.assertEqual(len(groups), 1)
        group = next(iter(groups.values()))
        self.assertEqual(group.total_amount, 3_000_000)
        self.assertEqual(group.key.month_end_crossings, 2)
        self.assertEqual(group.key.maturity_year_month, "2025-03")

    def test_default_rate_bucket_is_exactly_one_basis_point(self):
        self.assertEqual(RATE_BUCKET_WIDTH, 0.0001)
        lower = rate_bucket_low(0.0135)
        upper = rate_bucket_low(0.0136)
        self.assertAlmostEqual(lower, 0.0135)
        self.assertAlmostEqual(upper, 0.0136)
        self.assertAlmostEqual(upper - lower, 0.0001)

    def test_same_month_different_maturity_days_stay_separate(self):
        rows = [
            {
                "adjusted_maturity_date": maturity,
                "remaining_face_value_cents": 100_000_000,
                "buy_rate": 0.015,
                "source": "direct",
                "bill_type": "silver",
                "is_key_sector": 0,
            }
            for maturity in ("2025-03-10", "2025-03-20")
        ]
        groups = aggregate_holdings(rows, date(2025, 1, 15))
        self.assertEqual(len(groups), 2)
        self.assertEqual(
            {
                group.key.adjusted_maturity_date
                for group in groups.values()
            },
            {"2025-03-10", "2025-03-20"},
        )

    def test_new_baseline_fields_are_loaded_and_weight_is_group_dimension(self):
        path = self.root / "baseline.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(
            [
                "数据日期",
                "科目",
                "借据余额",
                "账面余额折人民币",
                "公允价值变动",
                "票面利率",
                "原始起息日期",
                "借据到期日",
                "票据权重",
                "是否重点领域贷款",
            ]
        )
        for weight in (0.4, 0.75):
            sheet.append(
                [
                    date(2024, 12, 31),
                    12501,
                    1_000_000,
                    1_000_000,
                    12_345,
                    0.02,
                    date(2024, 12, 1),
                    date(2025, 3, 10),
                    weight,
                    1,
                ]
            )
        workbook.save(path)

        self.loader.load_initial_holdings(path)
        connection = self.db.connect()
        try:
            rows = connection.execute(
                "SELECT * FROM bills WHERE status='holding'"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual({float(row["bill_weight"]) for row in rows}, {0.4, 0.75})
        self.assertTrue(all(row["is_key_sector"] for row in rows))
        self.assertTrue(
            all(row["initial_fair_value_change_cents"] == 1_234_500 for row in rows)
        )
        groups = aggregate_holdings(rows, date(2025, 1, 15))
        self.assertEqual(len(groups), 2)
        self.assertEqual({group.key.bill_weight for group in groups.values()}, {0.4, 0.75})


if __name__ == "__main__":
    unittest.main()
