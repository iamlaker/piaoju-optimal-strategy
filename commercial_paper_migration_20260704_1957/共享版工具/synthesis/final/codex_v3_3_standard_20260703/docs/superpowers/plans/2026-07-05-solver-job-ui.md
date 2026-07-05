# Solver Job UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the fixed-result dashboard flow with a job-driven flow where UI configuration submits a MindOpt batch, tracks status, and displays the selected job result.

**Architecture:** Add a lightweight job registry module that reads and writes job metadata in the existing `jobs/` directory and launches `scripts/mindopt_job_runner.py` in the background. Streamlit reads the selected job's SQLite/report paths from session state, while keeping the current 181D result as the default fallback. MindOpt IIS is staged as a follow-up diagnostic invoked for infeasible jobs.

**Tech Stack:** Python, Streamlit, SQLite, existing MindOpt CLI runner, unittest.

---

### Task 1: Job Registry

**Files:**
- Create: `src/bill_agent/jobs.py`
- Test: `tests/tests/test_jobs.py`

- [x] **Step 1: Write failing tests**

Cover job listing, selected job output paths, and background submission through `subprocess.Popen`.

- [x] **Step 2: Verify red**

Run: `python -m unittest tests.tests.test_jobs`

Expected: fail because `bill_agent.jobs` does not exist.

- [x] **Step 3: Implement registry**

Create `JobSubmission`, `SolverJob`, `list_solver_jobs`, `selected_job_paths`, and `submit_solver_job`.

- [x] **Step 4: Verify green**

Run: `python -m unittest tests.tests.test_jobs`

Expected: pass.

### Task 2: Runner Metadata

**Files:**
- Modify: `scripts/mindopt_job_runner.py`

- [x] **Step 1: Preserve submitted report directory**

Read `submission.json` in `start` and copy `report_dir` into `job.json`.

- [x] **Step 2: Generate reports during finalize**

After standard answer DB is written, run `scripts/build_standard_answer_report.py` when `report_dir` exists.

### Task 3: Streamlit Job Selection And Submission

**Files:**
- Modify: `src/bill_agent/app.py`
- Test: existing app smoke tests plus targeted path/job tests.

- [ ] **Step 1: Import job registry**

Use `JobSubmission`, `list_solver_jobs`, `selected_job_paths`, and `submit_solver_job`.

- [ ] **Step 2: Add selected path helpers**

Resolve SQLite/report directory from selected job in `st.session_state`; fall back to existing default paths.

- [ ] **Step 3: Add sidebar job selector**

List jobs from `APP_ROOT/jobs`, show status and selected output paths.

- [ ] **Step 4: Replace placeholder submit button**

Submit a background MindOpt job using current UI horizon/config defaults and show job id.

### Task 4: Verification

**Files:**
- Test commands only.

- [ ] **Step 1: Run unit tests**

Run: `python -m unittest tests.tests.test_jobs tests.tests.test_mindopt_job_runner tests.tests.test_app_paths tests.tests.test_lp`

- [ ] **Step 2: Restart Streamlit**

Run app on `127.0.0.1:8501` and confirm no startup exception.
