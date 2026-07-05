# Scenario Simulation Data Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a scenario data foundation for comparing ex-ante forecasts, actual market paths, and simulated actual strategy trades for the 2024-12-31 baseline.

**Architecture:** Keep scenario comparison data separate from the existing solver `rates`, `bills`, and `trades` tables. A focused `scenario_data` module owns schema creation, forecast path generation, and realistic placeholder actual-strategy trade generation. A script populates the current SQLite database and exports CSV files for future UI work.

**Tech Stack:** Python 3.11, SQLite, pandas-free standard library generation where possible, existing `BillDatabase` schema and calendar/domain helpers.

---

### Task 1: Scenario Schema

**Files:**
- Modify: `src/bill_agent/db.py`
- Create: `tests/tests/test_scenario_data.py`

- [ ] **Step 1: Add failing tests for scenario tables**

Create tests that initialize a temporary `BillDatabase`, then assert `scenario_rate_paths` and `actual_strategy_trades` exist with the required columns and composite uniqueness.

- [ ] **Step 2: Add schema to `SCHEMA_SQL`**

Add independent tables:
- `scenario_rate_paths`: keyed by scenario, as-of date, path kind, rate date, rate type, and tenor.
- `actual_strategy_trades`: keyed by strategy id and synthetic trade id, with fields matching passive direct/transfer bill rows plus actual strategy metadata.

- [ ] **Step 3: Run schema tests**

Run:
`python -m unittest tests.tests.test_scenario_data`

Expected: table tests pass.

### Task 2: Scenario Data Generator

**Files:**
- Create: `src/bill_agent/scenario_data.py`
- Modify: `tests/tests/test_scenario_data.py`

- [ ] **Step 1: Test rate path generation**

Seed actual `rates` rows for `TRANSFER`, `DR001`, and `NCD`; generate scenario paths for `2025-01-01` through `2026-05-31`; assert both `actual` and `forecast` paths are written and forecast deviation is modest.

- [ ] **Step 2: Test actual strategy simulation**

Seed passive-style direct and commercial-transfer bills; generate simulated actual trades from `2025-01-02`; assert no trade appears on `2025-01-01`, generated fields are plausible, and total volume stays near the donor passive population.

- [ ] **Step 3: Implement generator**

Implement deterministic generation with a fixed random seed:
- actual path copies existing rates into `scenario_rate_paths`.
- forecast path follows actual rates with smoothing, small bias, and bounded noise.
- actual strategy trades sample from passive direct and passive commercial transfer rows, applying conservative amount and rate perturbations.

- [ ] **Step 4: Run generator tests**

Run:
`python -m unittest tests.tests.test_scenario_data`

Expected: all tests pass.

### Task 3: Populate Current Database

**Files:**
- Create: `scripts/generate_scenario_simulation.py`
- Modify: `docs/sql/schema.sql`
- Modify: `README.md`

- [ ] **Step 1: Add CLI script**

The script accepts `--database`, `--scenario-id`, `--as-of-date`, `--start-date`, `--end-date`, `--trade-start-date`, and `--export-dir`. Defaults match:
- scenario id: `baseline_20241231_actual_vs_forecast`
- as-of date: `2024-12-31`
- start date: `2025-01-01`
- end date: `2026-05-31`
- trade start date: `2025-01-02`

- [ ] **Step 2: Export CSV outputs**

Export:
- `scenario_rate_paths.csv`
- `actual_strategy_trades.csv`
- `scenario_generation_summary.csv`

- [ ] **Step 3: Update SQL and README**

Regenerate `docs/sql/schema.sql` from `SCHEMA_SQL` and document the new scenario data role in the root README.

- [ ] **Step 4: Run end-to-end command**

Run the script against the current 181D solution database and confirm row counts in the summary.

### Task 4: Verification and Commit

**Files:**
- All modified files

- [ ] **Step 1: Run focused tests**

Run:
`python -m unittest tests.tests.test_scenario_data tests.tests.test_db`

- [ ] **Step 2: Run previous safety tests**

Run:
`python -m unittest tests.tests.test_app_paths tests.tests.test_jobs tests.tests.test_mindopt_job_runner tests.tests.test_lp`

- [ ] **Step 3: Inspect git status**

Run:
`git -c safe.directory="D:/workspace/commercial paper" status -sb`

- [ ] **Step 4: Commit**

Commit message:
`Add scenario forecast and actual strategy simulation data`
