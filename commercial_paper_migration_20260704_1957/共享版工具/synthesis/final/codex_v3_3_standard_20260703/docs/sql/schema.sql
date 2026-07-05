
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
