# Dashboard Two Module UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redesign the Streamlit dashboard around two business modules, with a polished three-page "look from now to future" workflow and scenario-comparison entry points.

**Architecture:** Keep the existing CSV/SQLite data loaders and solver job plumbing. Add focused UI helpers inside `src/bill_agent/app.py` for responsive cards, module navigation, tenor/product filters, and scenario comparison summaries. Avoid changing solver logic.

**Tech Stack:** Streamlit, Altair, pandas, SQLite, existing `bill_agent` data access helpers.

---

### Task 1: Navigation and Visual Shell

**Files:**
- Modify: `src/bill_agent/app.py`

- [ ] **Step 1: Replace the flat sidebar page list**

Create two module sections:
- `站在现在看未来`: `总览`, `详细展示`, `控制台`
- `站在过去看现在`: `三策略对比`, `假设 vs 实际`, `归因复盘`

- [ ] **Step 2: Add responsive CSS**

Add card grids that use CSS grid with `auto-fit` and `minmax`, so cards flow from 4 columns to 2 columns to 1 column without global zooming.

### Task 2: Future Overview Page

**Files:**
- Modify: `src/bill_agent/app.py`

- [ ] **Step 1: Reuse `render_overview_page` as the new first page**

Show:
- Scenario status strip
- Baseline metrics
- Future route chart
- Recent 3-day strategy
- Weekly strategy
- Income summary
- Future daily actions

- [ ] **Step 2: Keep charts bounded**

Set fixed, responsive chart heights and use tables only for concise previews.

### Task 3: Future Detail Page

**Files:**
- Modify: `src/bill_agent/app.py`

- [ ] **Step 1: Add filters**

Add time range, product multiselect, tenor multiselect (`O/N`, `1M` to `6M`), and metric grain controls.

- [ ] **Step 2: Reorganize content**

Show current assumptions, optimal strategy, scale and income, product/tenor flow, asset transition, and attribution sections.

### Task 4: Future Console Page

**Files:**
- Modify: `src/bill_agent/app.py`

- [ ] **Step 1: Reuse `render_scenario_page` and `render_audit_page`**

Put parameter/job control first and downloadable/audit material below.

### Task 5: Past-to-Present Entry Pages

**Files:**
- Modify: `src/bill_agent/app.py`

- [ ] **Step 1: Load scenario comparison tables**

Read `scenario_rate_paths` and `actual_strategy_trades` from the selected SQLite database.

- [ ] **Step 2: Render lightweight comparison previews**

Show placeholders for ex-ante optimal, hindsight optimal, and actual strategy, plus actual vs forecast rate and actual strategy trade previews.

### Task 6: Verification

**Files:**
- Modify: `tests/tests/test_app.py` or run existing tests

- [ ] **Step 1: Run existing app tests**

Run:
`python -m unittest tests.tests.test_app tests.tests.test_ui_views tests.tests.test_app_paths`

- [ ] **Step 2: Verify browser**

Open `http://127.0.0.1:8501/` and confirm the redesigned navigation and first page render without overlap.
