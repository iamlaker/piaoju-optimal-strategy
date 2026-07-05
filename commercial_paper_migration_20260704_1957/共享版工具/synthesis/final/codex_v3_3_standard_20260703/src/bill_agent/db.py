"""SQLite逐票账本与生命周期事务。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterator

from .domain import Bill, LifecycleStatus, default_bill_weight


def _bill_weight_or_default(bill: Bill) -> float:
    return (
        bill.bill_weight
        if bill.bill_weight is not None
        else default_bill_weight(bill.source, bill.bill_type)
    )


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS import_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TEXT,
    imported_rows INTEGER NOT NULL DEFAULT 0,
    quarantined_rows INTEGER NOT NULL DEFAULT 0,
    UNIQUE(source_file, source_sha256)
);

CREATE TABLE IF NOT EXISTS bills (
    id TEXT PRIMARY KEY,
    project_code INTEGER NOT NULL
        CHECK(project_code IN (12501,12502,12505,12506,12601,12602)),
    source TEXT NOT NULL CHECK(source IN ('direct','transfer')),
    bill_type TEXT NOT NULL CHECK(bill_type IN ('silver','commercial')),
    face_value_cents INTEGER NOT NULL CHECK(face_value_cents > 0),
    remaining_face_value_cents INTEGER NOT NULL
        CHECK(remaining_face_value_cents BETWEEN 0 AND face_value_cents),
    buy_rate REAL NOT NULL CHECK(buy_rate >= 0),
    buy_date TEXT NOT NULL,
    issue_date TEXT,
    contractual_maturity_date TEXT NOT NULL,
    adjusted_maturity_date TEXT NOT NULL,
    is_key_sector INTEGER NOT NULL DEFAULT 0 CHECK(is_key_sector IN (0,1)),
    bill_weight REAL NOT NULL DEFAULT 0.0 CHECK(bill_weight >= 0),
    initial_fair_value_change_cents INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'holding'
        CHECK(status IN (
            'holding','sold_outstanding','matured_held','matured_after_sale'
        )),
    source_file TEXT,
    source_sheet TEXT,
    source_row INTEGER,
    data_quality_flag TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK(adjusted_maturity_date >= contractual_maturity_date),
    CHECK(buy_date < adjusted_maturity_date),
    CHECK(issue_date IS NULL OR issue_date <= buy_date),
    UNIQUE(source_file, source_sheet, source_row)
);

CREATE INDEX IF NOT EXISTS idx_bills_holding
ON bills(status, adjusted_maturity_date);
CREATE INDEX IF NOT EXISTS idx_bills_group
ON bills(source, bill_type, buy_rate, adjusted_maturity_date, is_key_sector, bill_weight);
CREATE INDEX IF NOT EXISTS idx_bills_buy_date ON bills(buy_date);
CREATE INDEX IF NOT EXISTS idx_bills_maturity_date
ON bills(adjusted_maturity_date);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_date TEXT NOT NULL,
    bill_id TEXT NOT NULL REFERENCES bills(id),
    trade_type TEXT NOT NULL CHECK(trade_type IN ('buy','sell')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
    market_rate REAL NOT NULL CHECK(market_rate >= 0),
    realized_pnl_cents INTEGER,
    score REAL,
    group_key TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(decision_date);
CREATE INDEX IF NOT EXISTS idx_trades_bill ON trades(bill_id);

CREATE TABLE IF NOT EXISTS bill_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_date TEXT NOT NULL,
    bill_id TEXT NOT NULL REFERENCES bills(id),
    event_type TEXT NOT NULL CHECK(event_type IN ('buy','sell','mature')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
    trade_id INTEGER REFERENCES trades(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS rates (
    rate_date TEXT NOT NULL,
    rate_type TEXT NOT NULL,
    tenor TEXT NOT NULL DEFAULT '',
    rate_value REAL NOT NULL CHECK(rate_value >= 0),
    is_forecast INTEGER NOT NULL DEFAULT 0 CHECK(is_forecast IN (0,1)),
    source TEXT,
    PRIMARY KEY(rate_date, rate_type, tenor)
);

CREATE TABLE IF NOT EXISTS constraints (
    name TEXT NOT NULL,
    effective_from TEXT NOT NULL DEFAULT '',
    effective_to TEXT NOT NULL DEFAULT '',
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    PRIMARY KEY(name, effective_from, effective_to)
);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    snapshot_date TEXT NOT NULL,
    dimension_key TEXT NOT NULL,
    holding_amount_cents INTEGER NOT NULL CHECK(holding_amount_cents >= 0),
    on_balance_rwa_cents INTEGER NOT NULL CHECK(on_balance_rwa_cents >= 0),
    off_balance_rwa_cents INTEGER NOT NULL CHECK(off_balance_rwa_cents >= 0),
    PRIMARY KEY(snapshot_date, dimension_key)
);

CREATE TABLE IF NOT EXISTS simulation_daily (
    simulation_date TEXT PRIMARY KEY,
    opening_cash_cents INTEGER NOT NULL CHECK(opening_cash_cents >= 0),
    maturity_cash_cents INTEGER NOT NULL CHECK(maturity_cash_cents >= 0),
    passive_buy_cents INTEGER NOT NULL CHECK(passive_buy_cents >= 0),
    active_buy_cents INTEGER NOT NULL CHECK(active_buy_cents >= 0),
    sell_cents INTEGER NOT NULL CHECK(sell_cents >= 0),
    closing_cash_cents INTEGER NOT NULL CHECK(closing_cash_cents >= 0),
    solver_success INTEGER NOT NULL CHECK(solver_success IN (0,1)),
    solver_message TEXT NOT NULL,
    objective REAL,
    objective_mode TEXT NOT NULL DEFAULT 'comprehensive_return',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS solver_diagnostics (
    decision_date TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK(item_type IN (
        'relaxation','emergency_buy','emergency_sell'
    )),
    item_key TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    PRIMARY KEY(decision_date, item_type, item_key)
);

CREATE TABLE IF NOT EXISTS planned_operations (
    decision_date TEXT NOT NULL,
    plan_date TEXT NOT NULL,
    operation_type TEXT NOT NULL CHECK(operation_type IN (
        'buy','sell','holding','cash'
    )),
    item_key TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    PRIMARY KEY(decision_date, plan_date, operation_type, item_key)
);
CREATE INDEX IF NOT EXISTS idx_planned_operations_plan_date
ON planned_operations(plan_date);

CREATE TABLE IF NOT EXISTS planned_constraint_margins (
    decision_date TEXT NOT NULL,
    constraint_date TEXT NOT NULL,
    constraint_name TEXT NOT NULL,
    item_key TEXT NOT NULL DEFAULT '',
    margin_cents INTEGER NOT NULL,
    shadow_price REAL,
    PRIMARY KEY(decision_date, constraint_date, constraint_name, item_key)
);
CREATE INDEX IF NOT EXISTS idx_planned_constraint_margins_date
ON planned_constraint_margins(decision_date, constraint_date);

CREATE TABLE IF NOT EXISTS standard_answer_runs (
    decision_date TEXT PRIMARY KEY,
    evaluation_end TEXT NOT NULL,
    solver TEXT NOT NULL,
    solver_status TEXT NOT NULL,
    objective REAL NOT NULL,
    objective_mode TEXT NOT NULL DEFAULT 'comprehensive_return',
    total_buy_cents INTEGER NOT NULL CHECK(total_buy_cents >= 0),
    total_sell_cents INTEGER NOT NULL CHECK(total_sell_cents >= 0),
    terminal_cash_cents INTEGER NOT NULL CHECK(terminal_cash_cents >= 0),
    group_count INTEGER NOT NULL,
    buy_family_count INTEGER NOT NULL,
    variable_count INTEGER NOT NULL,
    equality_count INTEGER NOT NULL,
    inequality_count INTEGER NOT NULL,
    nonzero_count INTEGER NOT NULL,
    solve_seconds REAL NOT NULL,
    total_seconds REAL NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS actual_daily_balances (
    balance_date TEXT NOT NULL,
    project_code INTEGER NOT NULL
        CHECK(project_code IN (12501,12502,12505,12506,12601,12602)),
    closing_balance_cents INTEGER NOT NULL CHECK(closing_balance_cents >= 0),
    debit_amount_cents INTEGER CHECK(debit_amount_cents IS NULL OR debit_amount_cents >= 0),
    credit_amount_cents INTEGER CHECK(credit_amount_cents IS NULL OR credit_amount_cents >= 0),
    source_file TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(balance_date, project_code)
);
CREATE INDEX IF NOT EXISTS idx_actual_balances_date
ON actual_daily_balances(balance_date);

CREATE TABLE IF NOT EXISTS scenario_rate_paths (
    scenario_id TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    path_kind TEXT NOT NULL CHECK(path_kind IN ('actual','forecast')),
    rate_date TEXT NOT NULL,
    rate_type TEXT NOT NULL CHECK(rate_type IN ('TRANSFER','DR001','NCD')),
    tenor TEXT NOT NULL DEFAULT '',
    rate_value REAL NOT NULL CHECK(rate_value >= 0),
    source_note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(
        scenario_id, as_of_date, path_kind, rate_date, rate_type, tenor
    )
);
CREATE INDEX IF NOT EXISTS idx_scenario_rate_paths_lookup
ON scenario_rate_paths(scenario_id, path_kind, rate_date);

CREATE TABLE IF NOT EXISTS actual_strategy_trades (
    strategy_id TEXT NOT NULL,
    trade_id TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    trade_type TEXT NOT NULL CHECK(trade_type IN ('buy','sell')),
    project_code INTEGER NOT NULL
        CHECK(project_code IN (12501,12502,12505,12506,12601,12602)),
    source TEXT NOT NULL CHECK(source IN ('direct','transfer')),
    bill_type TEXT NOT NULL CHECK(bill_type IN ('silver','commercial')),
    face_value_cents INTEGER NOT NULL CHECK(face_value_cents > 0),
    buy_rate REAL NOT NULL CHECK(buy_rate >= 0),
    issue_date TEXT,
    contractual_maturity_date TEXT NOT NULL,
    adjusted_maturity_date TEXT NOT NULL,
    is_key_sector INTEGER NOT NULL CHECK(is_key_sector IN (0,1)),
    bill_weight REAL NOT NULL CHECK(bill_weight >= 0),
    source_note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(strategy_id, trade_id),
    CHECK(adjusted_maturity_date >= contractual_maturity_date),
    CHECK(trade_date < adjusted_maturity_date)
);
CREATE INDEX IF NOT EXISTS idx_actual_strategy_trades_scenario
ON actual_strategy_trades(scenario_id, trade_date);

CREATE TABLE IF NOT EXISTS quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    source_sheet TEXT,
    source_row INTEGER,
    error_code TEXT NOT NULL,
    error_message TEXT NOT NULL,
    raw_payload TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source_file, source_sheet, source_row, error_code)
);
"""

MIGRATION_SQL = """
ALTER TABLE bills ADD COLUMN bill_weight REAL NOT NULL DEFAULT 0.0 CHECK(bill_weight >= 0);
ALTER TABLE bills ADD COLUMN initial_fair_value_change_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE simulation_daily ADD COLUMN objective_mode TEXT NOT NULL DEFAULT 'comprehensive_return';
ALTER TABLE standard_answer_runs ADD COLUMN objective_mode TEXT NOT NULL DEFAULT 'comprehensive_return';
"""


def money_to_cents(value: float) -> int:
    return int(round(value * 100))


def cents_to_money(value: int) -> float:
    return value / 100.0


@dataclass(frozen=True, slots=True)
class SaleResult:
    trade_id: int
    amount: float
    remaining_face_value: float
    status: LifecycleStatus


@dataclass(frozen=True, slots=True)
class PurchaseOrder:
    bill: Bill
    market_rate: float
    group_key: str | None = None


@dataclass(frozen=True, slots=True)
class SaleOrder:
    bill_id: str
    decision_date: date
    amount: float
    market_rate: float
    realized_pnl: float
    score: float | None = None
    group_key: str | None = None


class BillDatabase:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self.connect()
        try:
            self._migrate_legacy_bills_before_schema(connection)
            connection.executescript(SCHEMA_SQL)
            self._apply_lightweight_migrations(connection)
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _migrate_legacy_bills_before_schema(connection: sqlite3.Connection) -> None:
        exists = connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='bills'
            """
        ).fetchone()
        if not exists:
            return
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(bills)").fetchall()
        }
        if "bill_weight" not in columns:
            connection.execute(
                """
                ALTER TABLE bills
                ADD COLUMN bill_weight REAL NOT NULL DEFAULT 0.0
                CHECK(bill_weight >= 0)
                """
            )
            connection.execute(
                """
                UPDATE bills
                SET bill_weight = CASE
                    WHEN source='direct' AND bill_type='silver' THEN 0.40
                    WHEN source='direct' AND bill_type='commercial' THEN 1.00
                    WHEN source='transfer' AND bill_type='silver' THEN 0.40
                    WHEN source='transfer' AND bill_type='commercial' THEN 0.40
                    ELSE bill_weight
                END
                """
            )
        else:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN bill_weight > 0 THEN 1 ELSE 0 END) AS positive_count
                FROM bills
                """
            ).fetchone()
            if row["total"] and not row["positive_count"]:
                # Repair legacy DBs opened by an intermediate migration that
                # added bill_weight with the SQLite default 0 before the
                # backfill rule existed. New data has mixed weights and is not
                # touched by this all-zero guard.
                connection.execute(
                    """
                    UPDATE bills
                    SET bill_weight = CASE
                        WHEN source='direct' AND bill_type='silver' THEN 0.40
                        WHEN source='direct' AND bill_type='commercial' THEN 1.00
                        WHEN source='transfer' AND bill_type='silver' THEN 0.40
                        WHEN source='transfer' AND bill_type='commercial' THEN 0.40
                        ELSE bill_weight
                    END
                    """
                )
        if "initial_fair_value_change_cents" not in columns:
            connection.execute(
                """
                ALTER TABLE bills
                ADD COLUMN initial_fair_value_change_cents
                INTEGER NOT NULL DEFAULT 0
                """
            )

    @staticmethod
    def _apply_lightweight_migrations(connection: sqlite3.Connection) -> None:
        statements = [
            statement.strip()
            for statement in MIGRATION_SQL.split(";")
            if statement.strip()
        ]
        bill_weight_added = False
        for statement in statements:
            try:
                connection.execute(statement)
                if "ADD COLUMN bill_weight" in statement:
                    bill_weight_added = True
            except sqlite3.OperationalError as error:
                if "duplicate column name" not in str(error).lower():
                    raise
        if bill_weight_added:
            connection.execute(
                """
                UPDATE bills
                SET bill_weight = CASE
                    WHEN source='direct' AND bill_type='silver' THEN 0.40
                    WHEN source='direct' AND bill_type='commercial' THEN 1.00
                    WHEN source='transfer' AND bill_type='silver' THEN 0.40
                    WHEN source='transfer' AND bill_type='commercial' THEN 0.40
                    ELSE bill_weight
                END
                """
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def insert_bill(
        self,
        bill: Bill,
        *,
        source_file: str | None = None,
        source_sheet: str | None = None,
        source_row: int | None = None,
        data_quality_flag: str | None = None,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO bills (
                    id, project_code, source, bill_type,
                    face_value_cents, remaining_face_value_cents,
                    buy_rate, buy_date, issue_date,
                    contractual_maturity_date, adjusted_maturity_date,
                    is_key_sector, bill_weight,
                    initial_fair_value_change_cents, status,
                    source_file, source_sheet, source_row, data_quality_flag
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    bill.bill_id,
                    bill.project_code,
                    bill.source.value,
                    bill.bill_type.value,
                    money_to_cents(bill.face_value),
                    money_to_cents(bill.remaining_face_value),
                    bill.buy_rate,
                    bill.buy_date.isoformat(),
                    bill.issue_date.isoformat() if bill.issue_date else None,
                    bill.contractual_maturity_date.isoformat(),
                    bill.adjusted_maturity_date.isoformat(),
                    int(bill.is_key_sector),
                    (
                        _bill_weight_or_default(bill)
                    ),
                    money_to_cents(bill.initial_fair_value_change),
                    bill.status.value,
                    source_file,
                    source_sheet,
                    source_row,
                    data_quality_flag,
                ),
            )

    def record_purchase(
        self,
        bill: Bill,
        *,
        market_rate: float,
        group_key: str | None = None,
    ) -> int:
        """原子记录主动买入、票据主表和生命周期事件。"""

        trade_ids = self.execute_batch(
            purchases=[PurchaseOrder(bill, market_rate, group_key)],
            sales=[],
        )
        return trade_ids[0]

    def execute_batch(
        self,
        *,
        purchases: list[PurchaseOrder],
        sales: list[SaleOrder],
    ) -> list[int]:
        """将当日全部买卖作为一个事务执行；任一失败则全部回滚。"""

        trade_ids: list[int] = []
        with self.transaction() as connection:
            # 当日买入先入账，随后同一事务内允许卖出。
            for order in purchases:
                bill = order.bill
                connection.execute(
                    """
                    INSERT INTO bills (
                        id, project_code, source, bill_type,
                        face_value_cents, remaining_face_value_cents,
                        buy_rate, buy_date, issue_date,
                        contractual_maturity_date, adjusted_maturity_date,
                        is_key_sector, bill_weight,
                        initial_fair_value_change_cents,
                        status, data_quality_flag
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        bill.bill_id,
                        bill.project_code,
                        bill.source.value,
                        bill.bill_type.value,
                        money_to_cents(bill.face_value),
                        money_to_cents(bill.remaining_face_value),
                        bill.buy_rate,
                        bill.buy_date.isoformat(),
                        bill.issue_date.isoformat() if bill.issue_date else None,
                        bill.contractual_maturity_date.isoformat(),
                        bill.adjusted_maturity_date.isoformat(),
                        int(bill.is_key_sector),
                        (
                            _bill_weight_or_default(bill)
                        ),
                        money_to_cents(bill.initial_fair_value_change),
                        bill.status.value,
                        "SYNTHETIC_TRANSFER_PURCHASE",
                    ),
                )
                cursor = connection.execute(
                    """
                    INSERT INTO trades (
                        decision_date, bill_id, trade_type, amount_cents,
                        market_rate, group_key
                    ) VALUES (?,?,'buy',?,?,?)
                    """,
                    (
                        bill.buy_date.isoformat(),
                        bill.bill_id,
                        money_to_cents(bill.face_value),
                        order.market_rate,
                        order.group_key,
                    ),
                )
                trade_id = int(cursor.lastrowid)
                trade_ids.append(trade_id)
                connection.execute(
                    """
                    INSERT INTO bill_events (
                        event_date, bill_id, event_type,
                        amount_cents, trade_id
                    ) VALUES (?,?,'buy',?,?)
                    """,
                    (
                        bill.buy_date.isoformat(),
                        bill.bill_id,
                        money_to_cents(bill.face_value),
                        trade_id,
                    ),
                )

            sale_rows: dict[str, sqlite3.Row] = {}
            sale_totals: dict[str, int] = {}
            for order in sales:
                amount_cents = money_to_cents(order.amount)
                if amount_cents <= 0:
                    raise ValueError("卖出金额必须大于0")
                sale_totals[order.bill_id] = (
                    sale_totals.get(order.bill_id, 0) + amount_cents
                )
            for bill_id, total_cents in sale_totals.items():
                row = connection.execute(
                    """
                    SELECT remaining_face_value_cents,
                           adjusted_maturity_date, status
                    FROM bills WHERE id=?
                    """,
                    (bill_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"票据不存在: {bill_id}")
                if row["status"] != LifecycleStatus.HOLDING.value:
                    raise ValueError(f"{bill_id}不是持有中票据")
                if total_cents > int(row["remaining_face_value_cents"]):
                    raise ValueError(f"{bill_id}卖出金额超过剩余面值")
                sale_rows[bill_id] = row

            sold_by_bill: dict[str, int] = {}
            for order in sales:
                row = sale_rows[order.bill_id]
                if order.decision_date >= date.fromisoformat(
                    row["adjusted_maturity_date"]
                ):
                    raise ValueError("实际到期日及以后不得卖出")
                amount_cents = money_to_cents(order.amount)
                cursor = connection.execute(
                    """
                    INSERT INTO trades (
                        decision_date, bill_id, trade_type, amount_cents,
                        market_rate, realized_pnl_cents, score, group_key
                    ) VALUES (?,?,'sell',?,?,?,?,?)
                    """,
                    (
                        order.decision_date.isoformat(),
                        order.bill_id,
                        amount_cents,
                        order.market_rate,
                        money_to_cents(order.realized_pnl),
                        order.score,
                        order.group_key,
                    ),
                )
                trade_id = int(cursor.lastrowid)
                trade_ids.append(trade_id)
                connection.execute(
                    """
                    INSERT INTO bill_events (
                        event_date, bill_id, event_type,
                        amount_cents, trade_id
                    ) VALUES (?,?,'sell',?,?)
                    """,
                    (
                        order.decision_date.isoformat(),
                        order.bill_id,
                        amount_cents,
                        trade_id,
                    ),
                )
                sold_by_bill[order.bill_id] = (
                    sold_by_bill.get(order.bill_id, 0) + amount_cents
                )
            for bill_id, sold_cents in sold_by_bill.items():
                remaining = (
                    int(sale_rows[bill_id]["remaining_face_value_cents"])
                    - sold_cents
                )
                status = (
                    LifecycleStatus.HOLDING.value
                    if remaining > 0
                    else LifecycleStatus.SOLD_OUTSTANDING.value
                )
                connection.execute(
                    """
                    UPDATE bills
                    SET remaining_face_value_cents=?, status=?
                    WHERE id=?
                    """,
                    (remaining, status, bill_id),
                )

        return trade_ids

    def record_simulation_day(
        self,
        *,
        simulation_date: date,
        opening_cash: float,
        maturity_cash: float,
        passive_buy: float,
        active_buy: float,
        sell: float,
        closing_cash: float,
        solver_success: bool,
        solver_message: str,
        objective: float | None,
        objective_mode: str = "comprehensive_return",
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO simulation_daily (
                    simulation_date, opening_cash_cents,
                    maturity_cash_cents, passive_buy_cents,
                    active_buy_cents, sell_cents, closing_cash_cents,
                    solver_success, solver_message, objective
                    , objective_mode
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(simulation_date) DO UPDATE SET
                    opening_cash_cents=excluded.opening_cash_cents,
                    maturity_cash_cents=excluded.maturity_cash_cents,
                    passive_buy_cents=excluded.passive_buy_cents,
                    active_buy_cents=excluded.active_buy_cents,
                    sell_cents=excluded.sell_cents,
                    closing_cash_cents=excluded.closing_cash_cents,
                    solver_success=excluded.solver_success,
                    solver_message=excluded.solver_message,
                    objective=excluded.objective,
                    objective_mode=excluded.objective_mode
                """,
                (
                    simulation_date.isoformat(),
                    money_to_cents(opening_cash),
                    money_to_cents(maturity_cash),
                    money_to_cents(passive_buy),
                    money_to_cents(active_buy),
                    money_to_cents(sell),
                    money_to_cents(closing_cash),
                    int(solver_success),
                    solver_message,
                    objective,
                    objective_mode,
                ),
            )

    def record_portfolio_snapshot(self, snapshot_date: date) -> None:
        """按银票/商票保存策略日终余额，供实际规模回溯。"""

        day = snapshot_date.isoformat()
        with self.transaction() as connection:
            connection.execute(
                "DELETE FROM daily_snapshots WHERE snapshot_date=?",
                (day,),
            )
            connection.execute(
                """
                WITH sold AS (
                    SELECT bill_id, SUM(amount_cents) AS sold_cents
                    FROM trades
                    WHERE trade_type='sell' AND decision_date <= ?
                    GROUP BY bill_id
                ),
                holding AS (
                    SELECT b.bill_type, b.source,
                           b.bill_weight,
                           b.face_value_cents-COALESCE(s.sold_cents,0) AS amount
                    FROM bills b
                    LEFT JOIN sold s ON s.bill_id=b.id
                    WHERE b.buy_date <= ?
                      AND b.adjusted_maturity_date > ?
                ),
                holding_summary AS (
                    SELECT bill_type,
                           SUM(CASE WHEN amount>0 THEN amount ELSE 0 END) AS holding,
                           SUM(CASE WHEN amount<=0 THEN 0 ELSE amount*bill_weight END) AS on_rwa
                    FROM holding
                    GROUP BY bill_type
                ),
                off_summary AS (
                    SELECT b.bill_type,
                           SUM(t.amount_cents * b.bill_weight * CASE
                               WHEN b.source='transfer' AND b.bill_type='silver' THEN 0.2
                               ELSE 1.0
                           END) AS off_rwa
                    FROM trades t
                    JOIN bills b ON b.id=t.bill_id
                    WHERE t.trade_type='sell'
                      AND t.decision_date <= ?
                      AND b.adjusted_maturity_date > ?
                    GROUP BY b.bill_type
                )
                INSERT INTO daily_snapshots(
                    snapshot_date, dimension_key, holding_amount_cents,
                    on_balance_rwa_cents, off_balance_rwa_cents
                )
                SELECT ?, 'bill_type:'||types.bill_type,
                       CAST(COALESCE(h.holding,0) AS INTEGER),
                       CAST(COALESCE(h.on_rwa,0) AS INTEGER),
                       CAST(COALESCE(o.off_rwa,0) AS INTEGER)
                FROM (
                    SELECT 'silver' AS bill_type
                    UNION ALL SELECT 'commercial'
                ) types
                LEFT JOIN holding_summary h ON h.bill_type=types.bill_type
                LEFT JOIN off_summary o ON o.bill_type=types.bill_type
                """,
                (day, day, day, day, day, day),
            )

    def upsert_actual_daily_balances(
        self,
        rows: list[
            tuple[date, int, float, float | None, float | None, str | None]
        ],
    ) -> None:
        """导入实际科目日终余额和借贷发生额。"""

        if not rows:
            return
        with self.transaction() as connection:
            connection.executemany(
                """
                INSERT INTO actual_daily_balances(
                    balance_date, project_code, closing_balance_cents,
                    debit_amount_cents, credit_amount_cents, source_file
                ) VALUES(?,?,?,?,?,?)
                ON CONFLICT(balance_date, project_code) DO UPDATE SET
                    closing_balance_cents=excluded.closing_balance_cents,
                    debit_amount_cents=excluded.debit_amount_cents,
                    credit_amount_cents=excluded.credit_amount_cents,
                    source_file=excluded.source_file,
                    updated_at=CURRENT_TIMESTAMP
                """,
                [
                    (
                        day.isoformat(),
                        int(project_code),
                        money_to_cents(closing_balance),
                        (
                            None
                            if debit_amount is None
                            else money_to_cents(debit_amount)
                        ),
                        (
                            None
                            if credit_amount is None
                            else money_to_cents(credit_amount)
                        ),
                        source_file,
                    )
                    for (
                        day,
                        project_code,
                        closing_balance,
                        debit_amount,
                        credit_amount,
                        source_file,
                    ) in rows
                ],
            )

    def record_solver_diagnostic(
        self,
        *,
        decision_date: date,
        relaxations: dict[str, float],
        emergency_buys: dict[tuple[date, str], float],
        emergency_sells: dict[tuple[date, str], float],
    ) -> None:
        """诊断结果仅留痕，不写入正式交易流水。"""

        rows: list[tuple[str, str, str, int]] = []
        rows.extend(
            (
                decision_date.isoformat(),
                "relaxation",
                key,
                max(0, money_to_cents(amount)),
            )
            for key, amount in relaxations.items()
        )
        for item_type, values in (
            ("emergency_buy", emergency_buys),
            ("emergency_sell", emergency_sells),
        ):
            rows.extend(
                (
                    decision_date.isoformat(),
                    item_type,
                    f"{day.isoformat()}|{group_id}",
                    max(0, money_to_cents(amount)),
                )
                for (day, group_id), amount in values.items()
                if amount > 0.005
            )
        with self.transaction() as connection:
            connection.execute(
                "DELETE FROM solver_diagnostics WHERE decision_date=?",
                (decision_date.isoformat(),),
            )
            connection.executemany(
                """
                INSERT INTO solver_diagnostics(
                    decision_date, item_type, item_key, amount_cents
                ) VALUES(?,?,?,?)
                """,
                rows,
            )

    def record_solver_plan(
        self,
        *,
        decision_date: date,
        buys: dict[tuple[date, str], float],
        sells: dict[tuple[date, str], float],
        holdings: dict[tuple[date, str], float],
        cash: dict[date, float],
        constraint_margins: dict[str, float],
        shadow_prices: dict[str, float],
    ) -> None:
        """保存某一决策日看到的未来完整预案。"""

        day = decision_date.isoformat()
        operation_rows: list[tuple[str, str, str, str, int]] = []
        for operation_type, values in (
            ("buy", buys),
            ("sell", sells),
            ("holding", holdings),
        ):
            operation_rows.extend(
                (
                    day,
                    plan_date.isoformat(),
                    operation_type,
                    item_key,
                    money_to_cents(amount),
                )
                for (plan_date, item_key), amount in values.items()
                if amount > 0.005
            )
        operation_rows.extend(
            (
                day,
                plan_date.isoformat(),
                "cash",
                "cash",
                money_to_cents(amount),
            )
            for plan_date, amount in cash.items()
            if amount > 0.005
        )
        margin_rows: list[tuple[str, str, str, str, int, float | None]] = []
        for label, margin in constraint_margins.items():
            head, _, constraint_date = label.partition("@")
            name, _, item_key = head.partition(":")
            margin_rows.append(
                (
                    day,
                    constraint_date,
                    name,
                    item_key,
                    money_to_cents(margin),
                    shadow_prices.get(label),
                )
            )
        with self.transaction() as connection:
            connection.execute(
                "DELETE FROM planned_operations WHERE decision_date=?",
                (day,),
            )
            connection.execute(
                "DELETE FROM planned_constraint_margins WHERE decision_date=?",
                (day,),
            )
            connection.executemany(
                """
                INSERT INTO planned_operations(
                    decision_date, plan_date, operation_type,
                    item_key, amount_cents
                ) VALUES(?,?,?,?,?)
                """,
                operation_rows,
            )
            connection.executemany(
                """
                INSERT INTO planned_constraint_margins(
                    decision_date, constraint_date, constraint_name,
                    item_key, margin_cents, shadow_price
                ) VALUES(?,?,?,?,?,?)
                """,
                margin_rows,
            )

    def record_standard_answer(
        self,
        *,
        decision_date: date,
        evaluation_end: date,
        solver: str,
        solver_status: str,
        objective: float,
        objective_mode: str = "comprehensive_return",
        total_buy: float,
        total_sell: float,
        terminal_cash: float,
        group_count: int,
        buy_family_count: int,
        variable_count: int,
        equality_count: int,
        inequality_count: int,
        nonzero_count: int,
        solve_seconds: float,
        total_seconds: float,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO standard_answer_runs(
                    decision_date, evaluation_end, solver, solver_status,
                    objective, objective_mode,
                    total_buy_cents, total_sell_cents,
                    terminal_cash_cents, group_count, buy_family_count,
                    variable_count, equality_count, inequality_count,
                    nonzero_count, solve_seconds, total_seconds
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(decision_date) DO UPDATE SET
                    evaluation_end=excluded.evaluation_end,
                    solver=excluded.solver,
                    solver_status=excluded.solver_status,
                    objective=excluded.objective,
                    objective_mode=excluded.objective_mode,
                    total_buy_cents=excluded.total_buy_cents,
                    total_sell_cents=excluded.total_sell_cents,
                    terminal_cash_cents=excluded.terminal_cash_cents,
                    group_count=excluded.group_count,
                    buy_family_count=excluded.buy_family_count,
                    variable_count=excluded.variable_count,
                    equality_count=excluded.equality_count,
                    inequality_count=excluded.inequality_count,
                    nonzero_count=excluded.nonzero_count,
                    solve_seconds=excluded.solve_seconds,
                    total_seconds=excluded.total_seconds,
                    created_at=CURRENT_TIMESTAMP
                """,
                (
                    decision_date.isoformat(),
                    evaluation_end.isoformat(),
                    solver,
                    solver_status,
                    float(objective),
                    objective_mode,
                    money_to_cents(total_buy),
                    money_to_cents(total_sell),
                    money_to_cents(terminal_cash),
                    int(group_count),
                    int(buy_family_count),
                    int(variable_count),
                    int(equality_count),
                    int(inequality_count),
                    int(nonzero_count),
                    float(solve_seconds),
                    float(total_seconds),
                ),
            )

    def insert_bills_batch(
        self,
        records: list[tuple[Bill, str, str, int, str | None]],
    ) -> int:
        """批量幂等导入，返回本次实际新增行数。"""

        if not records:
            return 0
        sql = """
            INSERT OR IGNORE INTO bills (
                id, project_code, source, bill_type,
                face_value_cents, remaining_face_value_cents,
                buy_rate, buy_date, issue_date,
                contractual_maturity_date, adjusted_maturity_date,
                is_key_sector, bill_weight,
                initial_fair_value_change_cents, status,
                source_file, source_sheet, source_row, data_quality_flag
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """
        values = [
            (
                bill.bill_id,
                bill.project_code,
                bill.source.value,
                bill.bill_type.value,
                money_to_cents(bill.face_value),
                money_to_cents(bill.remaining_face_value),
                bill.buy_rate,
                bill.buy_date.isoformat(),
                bill.issue_date.isoformat() if bill.issue_date else None,
                bill.contractual_maturity_date.isoformat(),
                bill.adjusted_maturity_date.isoformat(),
                int(bill.is_key_sector),
                _bill_weight_or_default(bill),
                money_to_cents(bill.initial_fair_value_change),
                bill.status.value,
                source_file,
                source_sheet,
                source_row,
                quality_flag,
            )
            for bill, source_file, source_sheet, source_row, quality_flag in records
        ]
        with self.transaction() as connection:
            before = connection.total_changes
            connection.executemany(sql, values)
            inserted = connection.total_changes - before
        return inserted

    def upsert_rates(
        self,
        rows: list[tuple[str, str, str, float, int, str]],
    ) -> int:
        if not rows:
            return 0
        with self.transaction() as connection:
            before = connection.total_changes
            connection.executemany(
                """
                INSERT INTO rates (
                    rate_date, rate_type, tenor, rate_value,
                    is_forecast, source
                ) VALUES (?,?,?,?,?,?)
                ON CONFLICT(rate_date, rate_type, tenor) DO UPDATE SET
                    rate_value=excluded.rate_value,
                    is_forecast=excluded.is_forecast,
                    source=excluded.source
                """,
                rows,
            )
            changed = connection.total_changes - before
        return changed

    def quarantine_rows(
        self,
        rows: list[tuple[str, str, int, str, str, str]],
    ) -> int:
        if not rows:
            return 0
        with self.transaction() as connection:
            before = connection.total_changes
            connection.executemany(
                """
                INSERT OR IGNORE INTO quarantine (
                    source_file, source_sheet, source_row,
                    error_code, error_message, raw_payload
                ) VALUES (?,?,?,?,?,?)
                """,
                rows,
            )
            inserted = connection.total_changes - before
        return inserted

    def sell_bill(
        self,
        *,
        bill_id: str,
        decision_date: date,
        amount: float,
        market_rate: float,
        realized_pnl: float,
        score: float | None = None,
        group_key: str | None = None,
    ) -> SaleResult:
        amount_cents = money_to_cents(amount)
        if amount_cents <= 0:
            raise ValueError("卖出金额必须大于0")
        with self.transaction() as connection:
            row = connection.execute(
                """
                SELECT remaining_face_value_cents, adjusted_maturity_date, status
                FROM bills WHERE id = ?
                """,
                (bill_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"票据不存在: {bill_id}")
            if row["status"] != LifecycleStatus.HOLDING.value:
                raise ValueError("只有持有中的票据可以卖出")
            if decision_date >= date.fromisoformat(row["adjusted_maturity_date"]):
                raise ValueError("实际到期日及以后不得卖出")
            remaining_cents = int(row["remaining_face_value_cents"])
            if amount_cents > remaining_cents:
                raise ValueError("卖出金额超过剩余面值")

            new_remaining = remaining_cents - amount_cents
            new_status = (
                LifecycleStatus.HOLDING
                if new_remaining > 0
                else LifecycleStatus.SOLD_OUTSTANDING
            )
            cursor = connection.execute(
                """
                INSERT INTO trades (
                    decision_date, bill_id, trade_type, amount_cents,
                    market_rate, realized_pnl_cents, score, group_key
                ) VALUES (?,?,'sell',?,?,?,?,?)
                """,
                (
                    decision_date.isoformat(),
                    bill_id,
                    amount_cents,
                    market_rate,
                    money_to_cents(realized_pnl),
                    score,
                    group_key,
                ),
            )
            trade_id = int(cursor.lastrowid)
            connection.execute(
                """
                INSERT INTO bill_events (
                    event_date, bill_id, event_type, amount_cents, trade_id
                ) VALUES (?,?,'sell',?,?)
                """,
                (
                    decision_date.isoformat(),
                    bill_id,
                    amount_cents,
                    trade_id,
                ),
            )
            connection.execute(
                """
                UPDATE bills
                SET remaining_face_value_cents = ?, status = ?
                WHERE id = ?
                """,
                (new_remaining, new_status.value, bill_id),
            )
        return SaleResult(
            trade_id=trade_id,
            amount=cents_to_money(amount_cents),
            remaining_face_value=cents_to_money(new_remaining),
            status=new_status,
        )

    def mature_due(self, as_of: date) -> tuple[int, float]:
        """将实际到期日等于as_of的持有/已售票据转为最终状态。"""

        with self.transaction() as connection:
            rows = connection.execute(
                """
                SELECT id, remaining_face_value_cents, status
                FROM bills
                WHERE adjusted_maturity_date = ?
                  AND status IN ('holding','sold_outstanding')
                """,
                (as_of.isoformat(),),
            ).fetchall()
            matured_amount = 0
            for row in rows:
                held_amount = int(row["remaining_face_value_cents"])
                old_status = LifecycleStatus(row["status"])
                new_status = (
                    LifecycleStatus.MATURED_HELD
                    if old_status is LifecycleStatus.HOLDING
                    else LifecycleStatus.MATURED_AFTER_SALE
                )
                if held_amount > 0:
                    matured_amount += held_amount
                    connection.execute(
                        """
                        INSERT INTO bill_events (
                            event_date, bill_id, event_type, amount_cents
                        ) VALUES (?,?,'mature',?)
                        """,
                        (as_of.isoformat(), row["id"], held_amount),
                    )
                connection.execute(
                    """
                    UPDATE bills SET remaining_face_value_cents = 0, status = ?
                    WHERE id = ?
                    """,
                    (new_status.value, row["id"]),
                )
        return len(rows), cents_to_money(matured_amount)
