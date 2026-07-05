# -*- coding: utf-8 -*-
"""票据买卖智能体 Streamlit 展示层。

展示层只读取标准答案的轻量 CSV / SQLite 结果，不在页面刷新时触发求解。
核心目标：
- 业务口径清晰：LP 目标值、业务综合收益、各项收益归因分开列示；
- 加载速度可控：默认只加载日汇总、产品期限流量、产品期限余额；
- 决策视角优先：先看经营结果，再看策略路径、资产结构、约束与审计。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable

import pandas as pd
import streamlit as st

from bill_agent.config import (
    DEFAULT_MONTH_END_BALANCE_SCHEDULE,
    RuntimeConfig,
    load_runtime_config,
    save_runtime_config,
)
from bill_agent.db import BillDatabase
from bill_agent.domain import ObjectiveMode
from bill_agent.jobs import (
    JobSubmission,
    SolverJob,
    displayable_solver_jobs,
    list_solver_jobs,
    selected_job_paths,
    submit_solver_job,
)

try:
    import altair as alt
except Exception:  # pragma: no cover - Streamlit fallback only
    alt = None


APP_TITLE = "票据最优策略模拟驾驶舱"
STANDARD_DECISION_DATE = date(2025, 1, 2)
STANDARD_EVALUATION_END = date(2025, 6, 30)
BASE_DATE = date(2024, 12, 31)
DATE_FMT = "%y/%m/%d"
YUAN_PER_YI = 100_000_000.0

MONTH_END_TARGETS = {
    date(2025, 1, 31): 3611.0,
    date(2025, 2, 28): 3583.0,
    date(2025, 3, 31): 3071.0,
    date(2025, 4, 30): 2802.0,
    date(2025, 5, 31): 2367.0,
    date(2025, 6, 30): 2244.0,
}

OBJECTIVE_MODE_LABELS = {
    ObjectiveMode.COMPREHENSIVE_RETURN: "综合收益最大化",
    ObjectiveMode.INTEREST_NON_INTEREST: "利息+非息收入最大化",
    ObjectiveMode.NON_INTEREST: "非息收入最大化",
}

# 基准日总览的展示口径。
# 余额采用用户确认的 24/12/31 账面余额；其他指标来自标准测算口径。
BASE_OVERVIEW = {
    "票据余额": 4484.0,
    "平均利率": 0.90,
    "平均剩余天数": 59.9,
    "表内风险加权资产": 1932.8,
    "期初浮盈": 0.54,
}

DAILY_FILE = "180天满血标准答案_每日汇总.csv"
FLOW_FILE = "180天满血标准答案_每日产品期限流量.csv"
BALANCE_FILE = "180天满血标准答案_每日产品期限余额.csv"
DETAIL_FILE = "180天满血标准答案_逐日操作明细.csv"
REPORT_FILE = "180天满血标准答案综合收益报告.md"

CHART_BG = "#fbfcfd"
PAPER_BG = "#f3f6f7"
PANEL_BG = "#ffffff"
GRID = "#dfe5ea"
TEXT = "#1f2933"
MUTED = "#7a8594"
JADE = "#4f9a77"
AMBER = "#d89a35"
BLUE = "#6f9fcf"
RED = "#d66d63"
PURPLE = "#8d83c9"


def find_workspace_root() -> Path:
    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "DASHBOARD.md").exists():
            return parent
    return current.parents[2]


APP_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = find_workspace_root()


def first_existing(paths: Iterable[Path]) -> Path:
    paths = list(paths)
    for path in paths:
        if path.exists():
            return path
    return paths[0]


def selected_solver_job_dir() -> Path | None:
    value = st.session_state.get("selected_solver_job_dir")
    return Path(value) if value else None


def solver_job_sort_key(job: SolverJob) -> str:
    return job.finished_at or job.started_at or job.submitted_at or job.job_id


def solver_job_group_key(job: SolverJob) -> str:
    base = job.start_date or "-"
    end = job.evaluation_end or "-"
    horizon = f"{job.horizon_days}D" if job.horizon_days else "-"
    return f"基准日 {base} / 收益测算日 {end} / 周期 {horizon}"


def solver_job_label(job: SolverJob) -> str:
    when = job.finished_at or job.started_at or job.submitted_at or "-"
    return f"{when} / {job.status} / {job.job_id}"


def current_solver_job(jobs: list[SolverJob]) -> SolverJob | None:
    selected = selected_solver_job_dir()
    if selected:
        found = next((job for job in jobs if job.job_dir == selected), None)
        if found:
            return found
    return jobs[0] if jobs else None


def run_job_runner_command(job_dir: Path, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(APP_ROOT / "scripts" / "mindopt_job_runner.py"),
            command,
            "--job-dir",
            str(job_dir),
        ],
        cwd=APP_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def standard_report_dir() -> Path:
    env = os.getenv("BILL_STANDARD_ANSWER_OUT")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    selected = selected_solver_job_dir()
    if selected:
        _db_path, report_dir = selected_job_paths(selected)
        if report_dir:
            candidates.append(report_dir)
    candidates.extend(
        [
            APP_ROOT / "standard_answer" / "reports_181d_v2",
            APP_ROOT / "standard_answer" / "reports",
            WORKSPACE_ROOT / "Codex共享区" / "standard_answer_180d_20260703",
            WORKSPACE_ROOT / "standard_answer_180d_tmp",
        ]
    )
    return first_existing(candidates)


def standard_db_path() -> Path:
    env = os.getenv("BILL_DB_PATH") or os.getenv("BILL_AGENT_DB")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    selected = selected_solver_job_dir()
    if selected:
        db_path, _report_dir = selected_job_paths(selected)
        if db_path:
            candidates.append(db_path)
    candidates.extend(
        [
            APP_ROOT / "data" / "strategy_1231_v2_reimport_181d_solutiontarget1.sqlite",
            APP_ROOT / "data" / "strategy_1231_standard_answer.sqlite",
            APP_ROOT / "data" / "strategy_1231_base.sqlite",
            WORKSPACE_ROOT / "strategy_1231_standard_answer.sqlite",
        ]
    )
    return first_existing(candidates)


def mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


@st.cache_data(show_spinner=False)
def read_csv_cached(path_text: str, file_mtime_ns: int) -> pd.DataFrame:
    del file_mtime_ns
    path = Path(path_text)
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, encoding="utf-8-sig")


@st.cache_data(show_spinner=False)
def read_text_cached(path_text: str, file_mtime_ns: int) -> str:
    del file_mtime_ns
    path = Path(path_text)
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8-sig")


@st.cache_data(show_spinner=False)
def read_bytes_cached(path_text: str, file_mtime_ns: int) -> bytes:
    del file_mtime_ns
    path = Path(path_text)
    if not path.exists():
        return b""
    return path.read_bytes()


@st.cache_data(show_spinner=False)
def query_sqlite_cached(db_text: str, file_mtime_ns: int, sql: str) -> pd.DataFrame:
    del file_mtime_ns
    db = Path(db_text)
    if not db.exists():
        return pd.DataFrame()
    try:
        with sqlite3.connect(db) as conn:
            return pd.read_sql_query(sql, conn)
    except Exception:
        return pd.DataFrame()


@st.cache_data(show_spinner=False)
def load_baseline_overview_from_db(
    db_text: str,
    file_mtime_ns: int,
    baseline_date: date,
) -> dict[str, float | str]:
    del file_mtime_ns
    db = Path(db_text)
    if not db.exists():
        return {**BASE_OVERVIEW, "数据源": "固定回退值"}
    sql = """
        SELECT remaining_face_value_cents, buy_rate, adjusted_maturity_date,
               bill_weight, initial_fair_value_change_cents
        FROM bills
        WHERE buy_date <= ?
          AND adjusted_maturity_date > ?
    """
    try:
        with sqlite3.connect(db) as conn:
            rows = conn.execute(
                sql,
                (baseline_date.isoformat(), baseline_date.isoformat()),
            ).fetchall()
    except Exception:
        return {**BASE_OVERVIEW, "数据源": "固定回退值"}
    total_yuan = sum(int(row[0]) for row in rows) / 100.0
    if total_yuan <= 0:
        return {**BASE_OVERVIEW, "数据源": "固定回退值"}
    weighted_rate = (
        sum((int(row[0]) / 100.0) * float(row[1]) for row in rows)
        / total_yuan
        * 100.0
    )
    weighted_days = (
        sum(
            (int(row[0]) / 100.0)
            * (date.fromisoformat(str(row[2])) - baseline_date).days
            for row in rows
        )
        / total_yuan
    )
    on_balance_rwa = sum((int(row[0]) / 100.0) * float(row[3]) for row in rows)
    opening_unrealized = sum(int(row[4]) for row in rows) / 100.0
    return {
        "票据余额": total_yuan / YUAN_PER_YI,
        "平均利率": weighted_rate,
        "平均剩余天数": weighted_days,
        "表内风险加权资产": on_balance_rwa / YUAN_PER_YI,
        "期初浮盈": opening_unrealized / YUAN_PER_YI,
        "数据源": "当前SQLite",
    }


def clean_numeric(series: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")
    return pd.to_numeric(
        series.astype(str).str.replace(",", "", regex=False).str.strip(),
        errors="coerce",
    )


def normalise_numeric(frame: pd.DataFrame, skip: set[str] | None = None) -> pd.DataFrame:
    skip = skip or set()
    output = frame.copy()
    numeric_tokens = ("亿元", "万元", "利率", "天数", "RWA", "风险")
    for column in output.columns:
        if column in skip:
            continue
        if any(token in column for token in numeric_tokens):
            output[column] = clean_numeric(output[column])
    return output


def load_daily_summary() -> pd.DataFrame:
    path = standard_report_dir() / DAILY_FILE
    frame = read_csv_cached(str(path), mtime_ns(path))
    if frame.empty:
        return frame
    frame = normalise_numeric(frame, {"日期"})
    frame["日期"] = pd.to_datetime(frame["日期"])
    frame["日期显示"] = frame["日期"].dt.strftime(DATE_FMT)
    frame = add_return_columns(frame)
    return frame


def load_flow_by_product_tenor() -> pd.DataFrame:
    path = standard_report_dir() / FLOW_FILE
    frame = read_csv_cached(str(path), mtime_ns(path))
    if frame.empty:
        return frame
    frame = normalise_numeric(frame, {"日期", "来源", "票据类型", "产品", "期限"})
    frame["日期"] = pd.to_datetime(frame["日期"])
    frame["日期显示"] = frame["日期"].dt.strftime(DATE_FMT)
    frame["产品简称"] = frame.apply(product_short, axis=1)
    frame["期限排序"] = frame["期限"].map(tenor_order).fillna(999).astype(int)
    return frame


def load_balance_by_product_tenor() -> pd.DataFrame:
    path = standard_report_dir() / BALANCE_FILE
    frame = read_csv_cached(str(path), mtime_ns(path))
    if frame.empty:
        return frame
    frame = normalise_numeric(frame, {"日期", "来源", "票据类型", "产品", "期限"})
    frame["日期"] = pd.to_datetime(frame["日期"])
    frame["日期显示"] = frame["日期"].dt.strftime(DATE_FMT)
    frame["产品简称"] = frame.apply(product_short, axis=1)
    frame["期限排序"] = frame["期限"].map(tenor_order).fillna(999).astype(int)
    frame["表内风险加权资产（亿元）"] = frame.apply(
        lambda row: row.get("余额（亿元）", 0.0) * on_balance_rwa_weight(row),
        axis=1,
    )
    frame["期限近似天数"] = frame["期限"].map(tenor_days).fillna(0.0)
    return frame


def load_standard_run() -> pd.DataFrame:
    sql = """
        SELECT decision_date, evaluation_end, solver, solver_status,
               objective,
               total_buy_cents / 100.0 AS total_buy_yuan,
               total_sell_cents / 100.0 AS total_sell_yuan,
               terminal_cash_cents / 100.0 AS terminal_cash_yuan,
               variable_count, equality_count, inequality_count, nonzero_count,
               solve_seconds, total_seconds, created_at
        FROM standard_answer_runs
        ORDER BY created_at DESC
        LIMIT 1
    """
    db = standard_db_path()
    return query_sqlite_cached(str(db), mtime_ns(db), sql)


def load_transfer_rates() -> pd.DataFrame:
    sql = """
        SELECT rate_date, tenor, rate_value, is_forecast
        FROM rates
        WHERE rate_type='TRANSFER'
        ORDER BY rate_date, tenor
    """
    db = standard_db_path()
    frame = query_sqlite_cached(str(db), mtime_ns(db), sql)
    if frame.empty:
        return frame
    frame["日期"] = pd.to_datetime(frame["rate_date"])
    frame["期限"] = frame["tenor"].astype(str)
    frame["市场利率（%）"] = clean_numeric(frame["rate_value"]) * 100.0
    frame["数据类型"] = frame["is_forecast"].map({0: "实际", 1: "预测"}).fillna("未知")
    frame["日期显示"] = frame["日期"].dt.strftime(DATE_FMT)
    return frame[["日期", "日期显示", "期限", "市场利率（%）", "数据类型"]]


def load_operation_details() -> pd.DataFrame:
    path = standard_report_dir() / DETAIL_FILE
    frame = read_csv_cached(str(path), mtime_ns(path))
    if frame.empty:
        return frame
    frame = normalise_numeric(
        frame,
        {"日期", "操作", "来源", "票据类型", "期限", "科目编码", "到期日", "分组"},
    )
    frame["日期"] = pd.to_datetime(frame["日期"])
    frame["日期显示"] = frame["日期"].dt.strftime(DATE_FMT)
    return frame


def product_short(row: pd.Series) -> str:
    source = str(row.get("来源", ""))
    bill_type = str(row.get("票据类型", ""))
    source_name = "直贴" if "直贴" in source else "转贴"
    type_name = "商票" if "商业" in bill_type or "商票" in bill_type else "银票"
    return f"{source_name}-{type_name}"


def tenor_order(value: object) -> int:
    text = str(value).upper()
    if text == "ON":
        return 0
    if text.endswith("M"):
        try:
            return int(text[:-1])
        except ValueError:
            return 999
    return 999


def tenor_days(value: object) -> float:
    order = tenor_order(value)
    if order == 999:
        return 0.0
    if order == 0:
        return 1.0
    return float(order * 30)


def on_balance_rwa_weight(row: pd.Series) -> float:
    source = str(row.get("来源", ""))
    bill_type = str(row.get("票据类型", ""))
    if "商业" in bill_type or "商票" in bill_type:
        return 1.0 if "直贴" in source else 0.4
    return 0.4


def add_return_columns(daily: pd.DataFrame) -> pd.DataFrame:
    output = daily.copy()
    output["累计票据利息支出（亿元）"] = -output["累计票据利息支出（万元）"] / 10_000.0
    output["累计票据利息收入（亿元）"] = output["累计票据利息收入（万元）"] / 10_000.0
    output["累计票据买卖价差（亿元）"] = output["累计非息净收入（万元）"] / 10_000.0
    output["累计票据浮盈变动（亿元）"] = output["累计浮盈变化（万元）"] / 10_000.0
    output["累计现金利息收入（亿元）"] = output["累计现金利息收入（万元）"] / 10_000.0
    output["累计现金利息支出（亿元）"] = -output["累计现金利息支出（万元）"] / 10_000.0
    output["累计综合收益（亿元）"] = (
        output["累计票据利息收入（亿元）"]
        + output["累计票据买卖价差（亿元）"]
        + output["累计票据利息支出（亿元）"]
        + output["累计票据浮盈变动（亿元）"]
        + output["累计现金利息收入（亿元）"]
        + output["累计现金利息支出（亿元）"]
    )
    output["当日票据利息支出（亿元）"] = -output["当日票据利息支出（万元）"] / 10_000.0
    output["当日综合收益（亿元）"] = (
        output["当日票据利息收入（万元）"]
        + output["当日非息净收入（万元）"]
        - output["当日票据利息支出（万元）"]
        + output["当日浮盈变化（万元）"]
        + output["当日现金利息收入（万元）"]
        - output["当日现金利息支出（万元）"]
    ) / 10_000.0
    return output


def filtered_date_range(frame: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    if frame.empty:
        return frame
    mask = (frame["日期"].dt.date >= start) & (frame["日期"].dt.date <= end)
    return frame.loc[mask].copy()


def dynamic_number(value: float | int | None) -> str:
    if value is None or pd.isna(value):
        return "—"
    value = float(value)
    abs_value = abs(value)
    if abs_value >= 100:
        return f"{value:,.0f}"
    if abs_value >= 10:
        return f"{value:,.1f}"
    return f"{value:,.2f}"


def amount_yi(value: float | int | None) -> str:
    return f"{dynamic_number(value)} 亿元"


def amount_wan(value: float | int | None) -> str:
    return f"{dynamic_number(value)} 万元"


def pct(value: float | int | None) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):.2f}%"


def days(value: float | int | None) -> str:
    if value is None or pd.isna(value):
        return "—"
    return f"{dynamic_number(value)} 天"


def short_date(value: pd.Timestamp | date | str) -> str:
    return pd.to_datetime(value).strftime(DATE_FMT)


def total_business_return_yi(daily: pd.DataFrame) -> float:
    if daily.empty:
        return 0.0
    return float(daily.iloc[-1]["累计综合收益（亿元）"])


def standard_objective_yi(run: pd.DataFrame | None = None) -> float | None:
    if run is None:
        run = load_standard_run()
    if run.empty or "objective" not in run:
        return None
    value = run.iloc[0].get("objective")
    if pd.isna(value):
        return None
    return float(value) / 100_000_000.0


def pnl_components(daily: pd.DataFrame, include_cash: bool = True) -> pd.DataFrame:
    if daily.empty:
        return pd.DataFrame()
    last = daily.iloc[-1]
    rows = [
        ("票据利息收入", last.get("累计票据利息收入（亿元）", 0.0), "收入"),
        ("票据买卖价差", last.get("累计票据买卖价差（亿元）", 0.0), "交易"),
        ("票据利息支出", last.get("累计票据利息支出（亿元）", 0.0), "成本"),
        ("票据浮盈变动", last.get("累计票据浮盈变动（亿元）", 0.0), "估值"),
    ]
    if include_cash:
        rows.extend(
            [
                ("现金利息收入", last.get("累计现金利息收入（亿元）", 0.0), "现金"),
                ("现金利息支出", last.get("累计现金利息支出（亿元）", 0.0), "现金"),
            ]
        )
    return pd.DataFrame(rows, columns=["收益项目", "金额（亿元）", "类别"])


def terminal_rwa(balance: pd.DataFrame, target_date: date | None = None) -> float:
    if balance.empty:
        return 0.0
    if target_date is None:
        target_date = balance["日期"].max().date()
    view = balance[balance["日期"].dt.date == target_date]
    if view.empty:
        return 0.0
    return float(view["表内风险加权资产（亿元）"].sum())


def average_remaining_days(balance: pd.DataFrame, target_date: date | None = None) -> float:
    if balance.empty:
        return 0.0
    if target_date is None:
        target_date = balance["日期"].max().date()
    view = balance[balance["日期"].dt.date == target_date]
    weight = view["余额（亿元）"].fillna(0.0)
    denominator = float(weight.sum())
    if denominator <= 0:
        return 0.0
    return float((view["期限近似天数"].fillna(0.0) * weight).sum() / denominator)


def weighted_rate(frame: pd.DataFrame, rate_col: str, weight_col: str = "余额（亿元）") -> float:
    if frame.empty or rate_col not in frame or weight_col not in frame:
        return 0.0
    weights = frame[weight_col].fillna(0.0)
    denominator = float(weights.sum())
    if denominator <= 0:
        return 0.0
    return float((frame[rate_col].fillna(0.0) * weights).sum() / denominator)


def month_end_check(daily: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for day, target in MONTH_END_TARGETS.items():
        matched = daily[daily["日期"].dt.date == day] if not daily.empty else pd.DataFrame()
        actual = float(matched.iloc[0]["票据余额（亿元）"]) if not matched.empty else None
        diff = None if actual is None else actual - target
        rows.append(
            {
                "是否生效": True,
                "月末日期": day.strftime(DATE_FMT),
                "目标余额（亿元）": target,
                "实际余额（亿元）": actual,
                "偏差（亿元）": diff,
                "状态": "通过" if diff is not None and abs(diff) <= 0.05 else "待核对",
            }
        )
    return pd.DataFrame(rows)


def month_ends_between(start: date, end: date) -> list[date]:
    cursor = date(start.year, start.month, 1)
    rows: list[date] = []
    while cursor <= end:
        next_month = (
            date(cursor.year + 1, 1, 1)
            if cursor.month == 12
            else date(cursor.year, cursor.month + 1, 1)
        )
        month_end_date = next_month - timedelta(days=1)
        if start <= month_end_date <= end:
            rows.append(month_end_date)
        cursor = next_month
    return rows


def config_database() -> BillDatabase:
    return BillDatabase(standard_db_path())


def load_ui_runtime_config() -> RuntimeConfig:
    try:
        return load_runtime_config(config_database())
    except Exception:
        return RuntimeConfig()


def objective_mode_options() -> list[str]:
    return [OBJECTIVE_MODE_LABELS[mode] for mode in ObjectiveMode]


def objective_mode_from_label(label: str) -> ObjectiveMode:
    for mode, mode_label in OBJECTIVE_MODE_LABELS.items():
        if label == mode_label:
            return mode
    return ObjectiveMode.COMPREHENSIVE_RETURN


def objective_label_index(mode: ObjectiveMode) -> int:
    labels = objective_mode_options()
    return labels.index(OBJECTIVE_MODE_LABELS[mode])


def month_target_rows(config: RuntimeConfig, start: date, end: date) -> pd.DataFrame:
    has_saved_schedule = bool(config.month_end_balance_schedule) or (
        config.month_end_balance is not None
    )
    rows = []
    for day in month_ends_between(start, end):
        default_target = DEFAULT_MONTH_END_BALANCE_SCHEDULE.get(day, 0.0)
        saved_target = config.month_end_balance_schedule.get(
            day,
            config.month_end_balance if config.month_end_balance is not None else default_target,
        )
        rows.append(
            {
                "是否生效": (
                    day in config.month_end_balance_schedule
                    or config.month_end_balance is not None
                    or (not has_saved_schedule and day in DEFAULT_MONTH_END_BALANCE_SCHEDULE)
                ),
                "月末日期": day.strftime(DATE_FMT),
                "目标余额（亿元）": saved_target / YUAN_PER_YI,
                "_date": day.isoformat(),
            }
        )
    return pd.DataFrame(rows)


def non_interest_rows(config: RuntimeConfig, start: date, end: date) -> pd.DataFrame:
    rows = []
    for day in month_ends_between(start, end):
        minimum = config.monthly_non_interest_minimum_schedule.get(day)
        rows.append(
            {
                "是否生效": minimum is not None,
                "月末日期": day.strftime(DATE_FMT),
                "非息收入最小值（亿元）": 0.0 if minimum is None else minimum / YUAN_PER_YI,
                "_date": day.isoformat(),
            }
        )
    return pd.DataFrame(rows)


def schedule_from_editor(frame: pd.DataFrame, value_column: str) -> dict[date, float]:
    schedule = {}
    for _, row in frame.iterrows():
        if bool(row.get("是否生效", False)):
            schedule[date.fromisoformat(str(row["_date"]))] = float(row[value_column]) * YUAN_PER_YI
    return schedule


def constraint_summary_rows(config: RuntimeConfig) -> list[dict[str, str]]:
    return [
        {"约束": "C1 总规模", "配置": amount_yi(config.total_scale / YUAN_PER_YI), "状态": "启用"},
        {"约束": "C2 月末余额", "配置": f"{len(config.month_end_balance_schedule)} 个月", "状态": "逐月配置"},
        {"约束": "C3 表内RWA", "配置": "—" if config.on_balance_rwa_limit is None else amount_yi(config.on_balance_rwa_limit / YUAN_PER_YI), "状态": "关闭" if config.on_balance_rwa_limit is None else "启用"},
        {"约束": "C4 表外RWA", "配置": "—" if config.off_balance_rwa_limit is None else amount_yi(config.off_balance_rwa_limit / YUAN_PER_YI), "状态": "关闭" if config.off_balance_rwa_limit is None else "启用"},
        {"约束": "C3+C4 表内外RWA总额", "配置": "—" if config.total_rwa_limit is None else amount_yi(config.total_rwa_limit / YUAN_PER_YI), "状态": "关闭" if config.total_rwa_limit is None else "启用"},
        {"约束": "C5 日买入限额", "配置": amount_yi(config.daily_buy_limit / YUAN_PER_YI), "状态": "启用"},
        {"约束": "C6 全口径日卖出限额", "配置": amount_yi(config.daily_sell_limit / YUAN_PER_YI), "状态": "启用"},
        {"约束": "C7 重点领域", "配置": "—" if config.key_sector_minimum is None else amount_yi(config.key_sector_minimum / YUAN_PER_YI), "状态": "关闭" if config.key_sector_minimum is None else "启用"},
        {"约束": "C10 月度非息收入最小值", "配置": f"{len(config.monthly_non_interest_minimum_schedule)} 个月", "状态": "关闭" if not config.monthly_non_interest_minimum_schedule else "逐月配置"},
    ]


def chart_config(chart: "alt.Chart") -> "alt.Chart":
    return (
        chart.configure_view(strokeWidth=0)
        .configure(background=CHART_BG)
        .configure_axis(
            labelColor=MUTED,
            titleColor=MUTED,
            gridColor=GRID,
            domainColor=GRID,
            tickColor=GRID,
            labelFontSize=11,
            titleFontSize=12,
        )
        .configure_legend(
            labelColor=TEXT,
            titleColor=MUTED,
            orient="top",
            direction="horizontal",
            symbolStrokeWidth=0,
        )
    )


def st_altair(chart: "alt.Chart", fallback: pd.DataFrame | None = None) -> None:
    if alt is None:
        if fallback is not None:
            st.dataframe(fallback, hide_index=True, width="stretch")
        else:
            st.info("当前环境缺少 Altair，无法渲染图表。")
        return
    st.altair_chart(chart_config(chart), use_container_width=True)


def rate_balance_chart(daily: pd.DataFrame, rates: pd.DataFrame) -> None:
    if alt is None or daily.empty:
        st.line_chart(daily.set_index("日期")[["票据余额（亿元）"]])
        return
    rate_view = rates[(rates["期限"] == "6M") & (rates["日期"].dt.date >= STANDARD_DECISION_DATE)]
    rate_view = rate_view[rate_view["日期"].dt.date <= STANDARD_EVALUATION_END]
    balance = daily[["日期", "票据余额（亿元）"]].copy()
    month_labels = balance[balance["日期"].dt.date.isin(MONTH_END_TARGETS.keys())].copy()
    month_labels["标签"] = month_labels["票据余额（亿元）"].map(amount_yi)

    rate_line = (
        alt.Chart(rate_view)
        .mark_line(color=JADE, strokeWidth=2.5)
        .encode(
            x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
            y=alt.Y("市场利率（%）:Q", axis=alt.Axis(title="6M国股转贴收益率（%）"), scale=alt.Scale(zero=False)),
            tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), alt.Tooltip("市场利率（%）:Q", format=".2f")],
        )
        .properties(height=205)
    )
    bars = (
        alt.Chart(balance)
        .mark_bar(color=BLUE, opacity=0.66)
        .encode(
            x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0, title=None)),
            y=alt.Y("票据余额（亿元）:Q", axis=alt.Axis(title="票据余额（亿元）"), scale=alt.Scale(zero=False)),
            tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), alt.Tooltip("票据余额（亿元）:Q", format=",.2f")],
        )
        .properties(height=235)
    )
    month_points = alt.Chart(month_labels).mark_point(color=AMBER, filled=True, size=62).encode(
        x="日期:T",
        y="票据余额（亿元）:Q",
        tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), alt.Tooltip("票据余额（亿元）:Q", format=",.2f")],
    )
    month_text = alt.Chart(month_labels).mark_text(dy=-12, color=TEXT, fontSize=11).encode(
        x="日期:T",
        y="票据余额（亿元）:Q",
        text="标签:N",
    )
    st_altair(alt.vconcat(rate_line, bars + month_points + month_text).resolve_scale(x="shared"))


def operation_bar_chart(view: pd.DataFrame, group_col: str = "产品简称") -> None:
    if view.empty:
        st.warning("当前筛选条件下没有操作数据。")
        return
    long_rows = []
    for _, row in view.iterrows():
        base = {"日期": row["日期"], "分组": row.get(group_col, "全部")}
        for action, col_name, sign in [
            ("主动买入", "发生金额（亿元）", 1),
            ("自然到期", "到期金额（亿元）", -1),
            ("转贴卖出", "卖出金额（亿元）", -1),
        ]:
            value = float(row.get(col_name, 0.0) or 0.0)
            if abs(value) > 1e-9:
                long_rows.append({**base, "操作": action, "金额（亿元）": value * sign})
    long = pd.DataFrame(long_rows)
    if long.empty:
        st.warning("当前筛选条件下没有买入、到期或卖出金额。")
        return
    long["图例"] = long["操作"] + "｜" + long["分组"].astype(str)
    if alt is None:
        st.bar_chart(long.pivot_table(index="日期", columns="图例", values="金额（亿元）", aggfunc="sum"))
        return
    bars = (
        alt.Chart(long)
        .mark_bar()
        .encode(
            x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
            y=alt.Y("金额（亿元）:Q", axis=alt.Axis(title="买入为正，卖出/到期为负（亿元）")),
            color=alt.Color("图例:N", legend=alt.Legend(columns=3)),
            tooltip=[
                alt.Tooltip("日期:T", format="%y/%m/%d"),
                "操作:N",
                "分组:N",
                alt.Tooltip("金额（亿元）:Q", format=",.2f"),
            ],
        )
        .properties(height=320)
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#142033", strokeWidth=2).encode(y="y:Q")
    st_altair(bars + zero)


def inject_css() -> None:
    st.markdown(
        f"""
        <style>
        :root {{
            --paper: {PAPER_BG};
            --panel: {PANEL_BG};
            --ink: #17202d;
            --muted: #667085;
            --line: #e4e9ed;
            --chart: {CHART_BG};
            --nav: #eef2f3;
            --jade: {JADE};
            --amber: {AMBER};
            --blue: {BLUE};
            --red: {RED};
        }}
        .stApp {{ background: var(--paper); color: var(--ink); }}
        .block-container {{
            max-width: 1540px;
            padding: .35rem clamp(.75rem, 1.6vw, 1.35rem) 2rem clamp(.75rem, 1.6vw, 1.35rem);
        }}
        #MainMenu,
        footer,
        header[data-testid="stHeader"],
        header [data-testid="stToolbar"],
        div[data-testid="stDecoration"],
        .stDeployButton {{
            visibility: hidden;
            display: none;
            height: 0;
        }}
        section[data-testid="stSidebar"] {{
            background:
              linear-gradient(180deg, #f8fafb 0%, #eef2f3 100%),
              repeating-linear-gradient(0deg, rgba(20,32,51,.035) 0, rgba(20,32,51,.035) 1px, transparent 1px, transparent 28px);
            border-right: 1px solid #dfe5ea;
            min-width: 18rem;
        }}
        section[data-testid="stSidebar"] * {{ color: #142033 !important; }}
        div[data-testid="stHorizontalBlock"] {{ gap: 1rem; }}
        div[data-testid="column"] {{ min-width: 0 !important; }}
        div[data-testid="stVegaLiteChart"],
        div[data-testid="stVegaLiteChart"] > div {{
            max-width: 100%;
            overflow: hidden;
        }}
        div[data-testid="stVegaLiteChart"] svg {{
            max-width: 100%;
            height: auto;
        }}
        h1, h2, h3 {{ letter-spacing: -0.035em; color: var(--ink); }}
        h1 {{ font-size: 2.05rem !important; font-weight: 850 !important; }}
        h2 {{ font-size: 1.28rem !important; margin-top: 1.2rem !important; }}
        h3 {{ font-size: 1.04rem !important; }}
        div[data-testid="stMetric"] {{
            background: linear-gradient(180deg, rgba(255,255,255,.99), rgba(250,252,253,.96));
            border: 1px solid var(--line);
            border-radius: 18px;
            padding: .72rem .9rem;
            box-shadow: 0 12px 32px rgba(23, 32, 45, .055);
        }}
        div[data-testid="stMetric"] label {{
            color: #6b7280;
            font-size: .75rem;
            letter-spacing: .04em;
        }}
        div[data-testid="stMetricValue"] {{
            color: #111827;
            font-family: "Bahnschrift", "DIN Alternate", "Microsoft YaHei UI", sans-serif;
            font-variant-numeric: tabular-nums;
        }}
        .hero {{
            position: relative;
            overflow: hidden;
            border: 1px solid #e4e9ed;
            background:
              radial-gradient(circle at 86% -20%, rgba(19,184,154,.16), rgba(19,184,154,0) 38%),
              linear-gradient(135deg, #ffffff 0%, #f6f9fa 100%);
            color: #142033;
            border-radius: 24px;
            padding: .85rem 1.1rem;
            box-shadow: 0 18px 44px rgba(31, 41, 55, .075);
            margin-bottom: .75rem;
        }}
        .hero:after {{
            content: "";
            position: absolute;
            right: -80px;
            top: -120px;
            width: 310px;
            height: 310px;
            border-radius: 50%;
            background: radial-gradient(circle, rgba(79,154,119,.11), rgba(79,154,119,0) 65%);
        }}
        .hero-kicker {{ color: #4c6f72; font-size: .66rem; letter-spacing: .16em; font-weight: 800; text-transform: uppercase; }}
        .hero-title {{ color: #142033; font-size: 1.35rem; font-weight: 850; margin: .12rem 0; }}
        .hero-copy {{ color: #526071; max-width: 980px; line-height: 1.45; font-size: .88rem; }}
        .signal-row {{ display: flex; gap: .5rem; flex-wrap: wrap; margin-top: .55rem; }}
        .signal {{
            border: 1px solid #e4e9ed;
            background: rgba(255,255,255,.78);
            border-radius: 999px;
            padding: .22rem .55rem;
            color: #536273;
            font-size: .74rem;
        }}
        .signal strong {{ color: #142033; }}
        .mini-card {{
            border: 1px solid #e4e9ed;
            background: linear-gradient(180deg, rgba(255,255,255,.98), rgba(250,252,253,.94));
            border-radius: 16px;
            padding: .62rem .72rem;
            margin-bottom: .55rem;
            box-shadow: 0 10px 26px rgba(31,41,55,.055);
        }}
        .mini-title {{
            color: #667085;
            font-size: .74rem;
            letter-spacing: .03em;
            margin-bottom: .28rem;
        }}
        .mini-value {{
            color: #142033;
            font-size: 1.08rem;
            font-weight: 850;
            line-height: 1.25;
        }}
        .mini-line {{
            display: flex;
            justify-content: space-between;
            gap: .8rem;
            color: #344054;
            font-size: .82rem;
            padding: .18rem 0;
            border-bottom: 1px dashed rgba(223,229,234,.9);
        }}
        .mini-line:last-child {{ border-bottom: none; }}
        .mini-muted {{ color: #667085; font-size: .76rem; line-height: 1.4; margin-top: .18rem; }}
        .chart-card {{
            background: {CHART_BG};
            border: 1px solid #e4e9ed;
            border-radius: 20px;
            padding: .8rem .9rem .55rem .9rem;
            box-shadow: 0 16px 38px rgba(31,41,55,.065);
        }}
        .chart-card h3 {{ color: #142033 !important; margin-top: .1rem !important; }}
        .chart-card .section-note {{ color: #667085; }}
        .note-card {{
            border: 1px solid var(--line);
            background: rgba(255,255,255,.94);
            border-radius: 18px;
            padding: .85rem .95rem;
            color: #4b5563;
            line-height: 1.65;
        }}
        .section-note {{
            color: var(--muted);
            font-size: .91rem;
            margin: -.25rem 0 .7rem 0;
            line-height: 1.55;
        }}
        .micro {{ color: var(--muted); font-size: .8rem; line-height: 1.55; }}
        div[data-testid="stDataFrame"] {{
            border: 1px solid var(--line);
            border-radius: 16px;
            overflow: hidden;
        }}
        .stTabs [data-baseweb="tab-list"] {{ gap: .4rem; }}
        .stTabs [data-baseweb="tab"] {{
            background: rgba(255,255,255,.78);
            border-radius: 999px;
            border: 1px solid var(--line);
            padding: .38rem .8rem;
        }}
        .new-hero {{
            display: grid;
            grid-template-columns: minmax(0, 1fr) auto;
            gap: 1rem;
            align-items: center;
            border: 1px solid #e4e9ed;
            background:
              radial-gradient(circle at 88% -10%, rgba(79,154,119,.10), rgba(79,154,119,0) 36%),
              linear-gradient(135deg, rgba(255,255,255,.98), rgba(249,251,252,.96));
            border-radius: 18px;
            padding: 1rem 1.15rem;
            box-shadow: 0 14px 34px rgba(31,41,55,.055);
            margin-bottom: .85rem;
        }}
        .new-hero h1 {{
            margin: .08rem 0 .24rem 0;
            font-size: 1.62rem !important;
            letter-spacing: 0;
        }}
        .new-hero p {{
            color: #667085;
            margin: 0;
            line-height: 1.5;
        }}
        .eyebrow {{
            color: {JADE};
            font-size: .72rem;
            letter-spacing: .12em;
            font-weight: 800;
        }}
        .status-stack {{
            display: grid;
            grid-template-columns: repeat(2, minmax(120px, auto));
            gap: .45rem;
        }}
        .status-stack span {{
            background: rgba(255,255,255,.86);
            border: 1px solid #e4e9ed;
            border-radius: 12px;
            padding: .42rem .58rem;
            color: #667085;
            font-size: .78rem;
            white-space: nowrap;
        }}
        .status-stack strong {{
            display: block;
            color: #17202d;
            font-size: .92rem;
            margin-top: .1rem;
        }}
        .kpi-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: .58rem;
            margin: .72rem 0 .95rem 0;
        }}
        .kpi-grid.tight {{
            grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
        }}
        .kpi-tile {{
            min-height: 82px;
            border: 1px solid #e4e9ed;
            background: linear-gradient(145deg, rgba(255,255,255,1), rgba(250,252,253,.96));
            border-radius: 14px;
            padding: .66rem .74rem;
            box-shadow: 0 10px 26px rgba(31,41,55,.052);
            overflow: hidden;
        }}
        .kpi-label {{
            color: #778195;
            font-size: .76rem;
            font-weight: 720;
        }}
        .kpi-value {{
            color: {JADE};
            font-family: "Bahnschrift", "DIN Alternate", "Microsoft YaHei UI", sans-serif;
            font-size: 1.3rem;
            font-weight: 850;
            line-height: 1.2;
            margin-top: .2rem;
            word-break: break-word;
        }}
        .kpi-note {{
            color: #667085;
            font-size: .76rem;
            line-height: 1.35;
            margin-top: .26rem;
        }}
        .compact {{
            padding-top: .54rem;
            padding-bottom: .54rem;
        }}
        .future-overview-grid {{
            display: grid;
            grid-template-columns: minmax(0, 1fr);
            gap: 1rem;
        }}
        .future-section {{
            min-width: 0;
            margin: .3rem 0 1rem 0;
        }}
        .future-section h3 {{
            margin: .15rem 0 .65rem 0 !important;
            font-size: 1.18rem !important;
            line-height: 1.25;
        }}
        .income-card-grid {{
            display: grid;
            grid-template-columns: minmax(190px, .85fr) minmax(0, 2.4fr);
            gap: .72rem;
            margin-bottom: .8rem;
        }}
        .income-card-side-grid {{
            display: grid;
            grid-template-columns: repeat(3, minmax(0, 1fr));
            gap: .72rem;
        }}
        .income-card {{
            border: 1px solid #e4e9ed;
            background: linear-gradient(145deg, rgba(255,255,255,.98), rgba(250,252,253,.95));
            border-radius: 14px;
            padding: .74rem .78rem;
            min-height: 96px;
            box-shadow: 0 10px 24px rgba(31,41,55,.05);
        }}
        .income-card.primary {{
            border-color: rgba(79,154,119,.32);
            background: linear-gradient(145deg, rgba(255,255,255,1), rgba(242,248,245,.96));
        }}
        .income-card-main {{
            min-height: 100%;
            display: flex;
            flex-direction: column;
            justify-content: center;
        }}
        .income-label {{
            color: #778195;
            font-size: .76rem;
            font-weight: 720;
        }}
        .income-value {{
            color: #17202d;
            font-family: "Bahnschrift", "DIN Alternate", "Microsoft YaHei UI", sans-serif;
            font-size: 1.34rem;
            font-weight: 850;
            line-height: 1.2;
            margin-top: .24rem;
            word-break: break-word;
        }}
        .income-card.primary .income-value {{ color: {JADE}; }}
        .income-card:not(.primary) .income-value {{
            font-size: 1.12rem;
        }}
        .income-note {{
            color: #667085;
            font-size: .75rem;
            margin-top: .22rem;
        }}
        .daily-action-toolbar {{
            color: #667085;
            font-size: .82rem;
            margin: -.5rem 0 .25rem 0;
        }}
        @media (max-width: 920px) {{
            .new-hero {{
                grid-template-columns: 1fr;
            }}
            .income-card-grid {{
                grid-template-columns: 1fr;
            }}
            .income-card-side-grid {{
                grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            }}
            .status-stack {{
                grid-template-columns: repeat(auto-fit, minmax(135px, 1fr));
            }}
            .block-container {{
                padding-left: .75rem;
                padding-right: .75rem;
            }}
        }}
        @media (max-width: 1180px) {{
            div[data-testid="stHorizontalBlock"] {{
                flex-wrap: wrap;
            }}
            div[data-testid="column"] {{
                flex: 1 1 420px !important;
                width: 100% !important;
            }}
        }}
        @media (max-width: 620px) {{
            .kpi-grid {{
                grid-template-columns: 1fr;
            }}
            .new-hero h1 {{
                font-size: 1.32rem !important;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_header() -> None:
    st.markdown(
        f"""
        <div class="hero">
          <div class="hero-kicker">Banker's Acceptance Strategy Console</div>
          <div class="hero-title">票据最优策略模拟驾驶舱</div>
          <div class="hero-copy">
            基于存量数据、未来模拟，通过多重约束条件下的线性规划寻求的收益最优策略参考。
          </div>
          <div class="signal-row">
            <span class="signal"><strong>基准日</strong> {BASE_DATE.strftime(DATE_FMT)}</span>
            <span class="signal"><strong>测算目标日</strong> {STANDARD_EVALUATION_END.strftime(DATE_FMT)}</span>
            <span class="signal"><strong>求解状态</strong> Optimal · 180D</span>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_metric_row(items: list[tuple[str, str, str | None]], columns: int | None = None) -> None:
    if not items:
        return
    cols = st.columns(columns or len(items))
    for col, (label, value, help_text) in zip(cols, items):
        col.metric(label, value, help=help_text)


def operation_lines_from_summary(summary: pd.Series | pd.DataFrame, weekly: bool = False) -> list[tuple[str, float]]:
    if isinstance(summary, pd.DataFrame):
        values = {
            "主动买入": float(summary["主动买入（亿元）"].sum()),
            "被动直贴": float(summary["被动直贴（亿元）"].sum()),
            "被动商票转贴": float(summary["被动商票转贴（亿元）"].sum()),
            "转贴卖出": float(summary["转贴卖出（亿元）"].sum()),
        }
    else:
        values = {
            "主动买入": float(summary.get("主动买入（亿元）", 0.0)),
            "被动直贴": float(summary.get("被动直贴（亿元）", 0.0)),
            "被动商票转贴": float(summary.get("被动商票转贴（亿元）", 0.0)),
            "转贴卖出": float(summary.get("转贴卖出（亿元）", 0.0)),
        }
    lines = [(name, amount) for name, amount in values.items() if abs(amount) > 1e-9]
    lines.sort(key=lambda item: abs(item[1]), reverse=True)
    if not lines:
        return [("暂无主要操作", 0.0)]
    return lines[:4 if weekly else 3]


def render_strategy_card(title: str, period_label: str, lines: list[tuple[str, float]]) -> None:
    line_html = "".join(
        f'<div class="mini-line"><span>{name}</span><strong>{amount_yi(amount)}</strong></div>'
        for name, amount in lines
    )
    st.markdown(
        f"""
        <div class="mini-card">
          <div class="mini-title">{title}</div>
          <div class="mini-muted">{period_label}</div>
          {line_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_income_components(components: pd.DataFrame) -> None:
    rows = [
        ("票据利息收入", float(components.loc[components["收益项目"] == "票据利息收入", "金额（亿元）"].sum())),
        ("票据非息收入", float(components.loc[components["收益项目"] == "票据买卖价差", "金额（亿元）"].sum())),
        ("票据利息支出", float(components.loc[components["收益项目"] == "票据利息支出", "金额（亿元）"].sum())),
        ("浮盈变化", float(components.loc[components["收益项目"] == "票据浮盈变动", "金额（亿元）"].sum())),
    ]
    frame = pd.DataFrame(rows, columns=["收益项目", "金额（亿元）"])
    frame["金额标签"] = frame["金额（亿元）"].map(amount_yi)
    frame["方向"] = frame["金额（亿元）"].map(lambda value: "正贡献" if value >= 0 else "负贡献")
    if alt is None:
        st.dataframe(frame, hide_index=True, width="stretch")
        return
    bars = (
        alt.Chart(frame)
        .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5)
        .encode(
            x=alt.X("收益项目:N", sort=None, axis=alt.Axis(orient="top", labelAngle=0, title=None)),
            y=alt.Y("金额（亿元）:Q", axis=alt.Axis(title="金额（亿元）")),
            color=alt.Color(
                "方向:N",
                scale=alt.Scale(domain=["正贡献", "负贡献"], range=[BLUE, RED]),
                legend=None,
            ),
            tooltip=["收益项目:N", alt.Tooltip("金额（亿元）:Q", format=",.4f")],
        )
        .properties(height=205)
    )
    labels = (
        alt.Chart(frame)
        .mark_text(dy=-8, color=TEXT, fontSize=11, fontWeight="bold")
        .encode(
            x=alt.X("收益项目:N", sort=None),
            y=alt.Y("金额（亿元）:Q"),
            text="金额标签:N",
        )
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#142033", strokeWidth=1.3).encode(y="y:Q")
    st_altair(bars + labels + zero)


def render_overview_page(daily: pd.DataFrame, flow: pd.DataFrame, balance: pd.DataFrame) -> None:
    render_header()
    if daily.empty:
        st.warning("未找到标准答案每日汇总 CSV。")
        return

    run = load_standard_run()
    last = daily.iloc[-1]
    components = pnl_components(daily, include_cash=False)
    baseline_overview = load_baseline_overview_from_db(
        str(standard_db_path()),
        mtime_ns(standard_db_path()),
        BASE_DATE,
    )
    overview_source = str(baseline_overview.get("数据源", "当前SQLite"))

    st.markdown("#### 基准日总览")
    render_metric_row(
        [
            ("基准日票据余额", amount_yi(baseline_overview["票据余额"]), f"{overview_source}：买入日不晚于基准日且基准日未到期的票据余额"),
            ("风险加权资产占用", amount_yi(baseline_overview["表内风险加权资产"]), f"{overview_source}：按票据 RWA 权重聚合"),
            ("平均利率", pct(baseline_overview["平均利率"]), f"{overview_source}：按基准日票据余额加权"),
            ("平均剩余天数", days(baseline_overview["平均剩余天数"]), f"{overview_source}：按调整到期日和余额加权"),
            ("期初浮盈", amount_yi(baseline_overview["期初浮盈"]), f"{overview_source}：期初公允价值变动合计"),
        ],
        columns=5,
    )

    st.markdown("#### 未来经营路线总览")
    first_day = daily.iloc[0]
    first_week = daily.head(7)
    left, right = st.columns([1.25, 1.15])
    with left:
        st.markdown('<div class="chart-card"><h3>利率预测与票据余额路径</h3>', unsafe_allow_html=True)
        rates = load_transfer_rates()
        rate_balance_chart(daily, rates)
        st.markdown("</div>", unsafe_allow_html=True)
    with right:
        st.markdown("#### 今日经营策略")
        render_strategy_card(
            "近日主要操作",
            f"{first_day['日期显示']}",
            operation_lines_from_summary(first_day),
        )
        st.markdown("#### 本周经营策略")
        render_strategy_card(
            "一周主要操作",
            f"{daily.iloc[0]['日期显示']}—{daily.iloc[min(6, len(daily) - 1)]['日期显示']}",
            operation_lines_from_summary(first_week, weekly=True),
        )

    st.markdown("#### 收益情况")
    income_left, income_right = st.columns([0.72, 1.68])
    with income_left:
        st.markdown(
            f"""
            <div class="mini-card">
              <div class="mini-title">综合收益</div>
              <div class="mini-value">{amount_yi(total_business_return_yi(daily))}</div>
              <div class="mini-muted">按经营展示口径列示</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with income_right:
        render_income_components(components)
    if not run.empty:
        objective = standard_objective_yi(run)
        st.caption(
            f"LP优化目标值：{amount_yi(objective)}；收益情况为经营展示口径。"
            if objective is not None
            else "LP目标值未读取到。"
        )

    st.subheader("今天以后怎么动")
    action_cols = ["日期显示", "主动买入（亿元）", "被动直贴（亿元）", "被动商票转贴（亿元）", "转贴卖出（亿元）", "票据余额（亿元）"]
    st.dataframe(
        daily[action_cols].head(14).style.format(
            {
                "主动买入（亿元）": dynamic_number,
                "被动直贴（亿元）": dynamic_number,
                "被动商票转贴（亿元）": dynamic_number,
                "转贴卖出（亿元）": dynamic_number,
                "票据余额（亿元）": dynamic_number,
            }
        ),
        hide_index=True,
        width="stretch",
    )


def render_strategy_page(daily: pd.DataFrame, flow: pd.DataFrame, balance: pd.DataFrame) -> None:
    st.title("未来最优策略")
    if daily.empty or flow.empty:
        st.warning("缺少每日汇总或产品期限流量文件。")
        return

    min_day = daily["日期"].min().date()
    max_day = daily["日期"].max().date()
    col_left, col_right = st.columns([0.28, 0.72])
    with col_left:
        start = st.date_input("开始日期", value=min_day, min_value=min_day, max_value=max_day)
        end = st.date_input("结束日期", value=max_day, min_value=min_day, max_value=max_day)
    with col_right:
        product_options = ["直贴-银票", "直贴-商票", "转贴-银票", "转贴-商票"]
        p1, p2 = st.columns(2)
        selected = []
        with p1:
            for name in product_options[:2]:
                if st.checkbox(name, value=True, key=f"strategy_{name}"):
                    selected.append(name)
        with p2:
            for name in product_options[2:]:
                if st.checkbox(name, value=True, key=f"strategy_{name}"):
                    selected.append(name)

    daily_view = filtered_date_range(daily, start, end)
    flow_view = filtered_date_range(flow, start, end)
    flow_view = flow_view[flow_view["产品简称"].isin(selected)].copy()
    balance_view = filtered_date_range(balance, start, end)
    balance_view = balance_view[balance_view["产品简称"].isin(selected)].copy()

    st.subheader("主要假设")
    st.markdown('<div class="section-note">利率只展示预测期间；被动直贴、被动商票转贴和重点领域为未来外生输入/预测输入。</div>', unsafe_allow_html=True)
    direct_total = float(flow_view[flow_view["来源"].eq("直贴")]["发生金额（亿元）"].sum())
    transfer_com_total = float(
        flow_view[(flow_view["来源"].eq("转贴")) & (flow_view["票据类型"].str.contains("商业", na=False))]["发生金额（亿元）"].sum()
    )
    maturity_total = float(flow_view["到期金额（亿元）"].sum())
    key_sector_proxy = direct_total * 0.0
    render_metric_row(
        [
            ("区间直贴规模合计", amount_yi(direct_total), None),
            ("区间商票转贴规模合计", amount_yi(transfer_com_total), "12602 被动买入、可主动卖出"),
            ("重点领域贷款合计", amount_yi(key_sector_proxy), "当前标准答案未单列重点领域预测，预留为外生输入"),
            ("区间自然到期合计", amount_yi(maturity_total), None),
        ],
        columns=4,
    )

    rates = load_transfer_rates()
    rates_view = rates[(rates["日期"].dt.date >= start) & (rates["日期"].dt.date <= end)] if not rates.empty else rates
    if not rates_view.empty and alt is not None:
        st.markdown('<div class="chart-card"><h3>预测利率与外生规模路径</h3>', unsafe_allow_html=True)
        rate_line = (
            alt.Chart(rates_view[rates_view["期限"].isin(["1M", "3M", "6M"])])
            .mark_line(strokeWidth=2)
            .encode(
                x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
                y=alt.Y("市场利率（%）:Q", scale=alt.Scale(zero=False)),
                color=alt.Color("期限:N"),
                tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), "期限:N", alt.Tooltip("市场利率（%）:Q", format=".2f")],
            )
            .properties(height=220)
        )
        exogenous = daily_view[["日期", "被动直贴（亿元）", "被动商票转贴（亿元）"]].melt("日期", var_name="预测项", value_name="金额（亿元）")
        exogenous = pd.concat(
            [
                exogenous,
                pd.DataFrame({"日期": daily_view["日期"], "预测项": "重点领域贷款预测", "金额（亿元）": 0.0}),
            ],
            ignore_index=True,
        )
        exo_bar = (
            alt.Chart(exogenous)
            .mark_bar(opacity=0.8)
            .encode(
                x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
                y=alt.Y("金额（亿元）:Q"),
                color=alt.Color("预测项:N"),
                tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), "预测项:N", alt.Tooltip("金额（亿元）:Q", format=",.2f")],
            )
            .properties(height=240)
        )
        st_altair(alt.vconcat(rate_line, exo_bar).resolve_scale(x="shared"))
        st.markdown("</div>", unsafe_allow_html=True)

    st.subheader("最优策略")
    terminal_day = daily_view["日期"].max().date() if not daily_view.empty else max_day
    terminal_balance = float(daily_view.iloc[-1]["票据余额（亿元）"]) if not daily_view.empty else 0.0
    active_buy = float(daily_view["主动买入（亿元）"].sum())
    sell_total = float(daily_view["转贴卖出（亿元）"].sum())
    render_metric_row(
        [
            ("期末余额", amount_yi(terminal_balance), None),
            ("区间主动买入", amount_yi(active_buy), None),
            ("区间转贴卖出", amount_yi(sell_total), None),
            ("期末风险加权资产", amount_yi(terminal_rwa(balance, terminal_day)), "简化 RWA 口径"),
        ],
        columns=4,
    )

    st.markdown('<div class="chart-card"><h3>第一层：总体规模与收益</h3>', unsafe_allow_html=True)
    if alt is not None:
        scale_data = daily_view[["日期", "票据余额（亿元）", "累计综合收益（亿元）"]].melt("日期", var_name="指标", value_name="数值")
        chart = (
            alt.Chart(scale_data)
            .mark_line(strokeWidth=2.4)
            .encode(
                x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
                y=alt.Y("数值:Q", scale=alt.Scale(zero=False)),
                color=alt.Color("指标:N"),
                tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), "指标:N", alt.Tooltip("数值:Q", format=",.2f")],
            )
            .properties(height=285)
        )
        st_altair(chart)
    else:
        st.line_chart(daily_view.set_index("日期")[["票据余额（亿元）", "累计综合收益（亿元）"]])
    st.markdown("</div>", unsafe_allow_html=True)

    st.markdown('<div class="chart-card"><h3>第二层：四大产品每日买入/卖出/到期</h3>', unsafe_allow_html=True)
    operation_bar_chart(flow_view, "产品简称")
    st.markdown("</div>", unsafe_allow_html=True)

    st.markdown('<div class="chart-card"><h3>第三层：分期限产品规模</h3>', unsafe_allow_html=True)
    operation_bar_chart(flow_view, "期限")
    st.markdown("</div>", unsafe_allow_html=True)


def render_asset_page(balance: pd.DataFrame) -> None:
    st.title("资产结构变迁")
    if balance.empty:
        st.warning("缺少每日产品期限余额文件。")
        return
    min_day = balance["日期"].min().date()
    max_day = balance["日期"].max().date()
    c1, c2, c3 = st.columns([0.24, 0.38, 0.38])
    selected_day = c1.date_input("查看日期", value=max_day, min_value=min_day, max_value=max_day)
    products = sorted(balance["产品简称"].dropna().unique())
    tenors = sorted(balance["期限"].dropna().unique(), key=tenor_order)
    selected_products = c2.multiselect("产品", products, default=products)
    selected_tenors = c3.multiselect("期限", tenors, default=tenors)

    view = balance[
        (balance["日期"].dt.date == selected_day)
        & (balance["产品简称"].isin(selected_products))
        & (balance["期限"].isin(selected_tenors))
    ].copy()
    total_balance = float(view["余额（亿元）"].sum()) if not view.empty else 0.0
    total_rwa = float(view["表内风险加权资产（亿元）"].sum()) if not view.empty else 0.0
    avg_rate = weighted_rate(view, "平均买入利率（%）")
    avg_days = average_remaining_days(view.assign(日期=pd.to_datetime(selected_day)), selected_day)
    render_metric_row(
        [
            ("票据余额", amount_yi(total_balance), None),
            ("表内风险加权资产", amount_yi(total_rwa), "直贴商票100%，其他按当前简化口径"),
            ("平均买入利率", pct(avg_rate), None),
            ("平均剩余期限", days(avg_days), "按期限桶近似"),
        ],
        columns=4,
    )

    left, right = st.columns([1.25, 1])
    with left:
        st.markdown('<div class="chart-card"><h3>产品 × 期限余额结构</h3>', unsafe_allow_html=True)
        if alt is not None:
            chart = (
                alt.Chart(view)
                .mark_bar()
                .encode(
                    x=alt.X("产品简称:N", axis=alt.Axis(orient="top", labelAngle=0)),
                    y=alt.Y("余额（亿元）:Q"),
                    color=alt.Color("期限:N", sort=tenors),
                    tooltip=["产品简称:N", "期限:N", alt.Tooltip("余额（亿元）:Q", format=",.2f"), alt.Tooltip("平均买入利率（%）:Q", format=".2f")],
                )
                .properties(height=335)
            )
            st_altair(chart)
        else:
            st.bar_chart(view.pivot_table(index="产品简称", columns="期限", values="余额（亿元）", aggfunc="sum"))
        st.markdown("</div>", unsafe_allow_html=True)
    with right:
        st.markdown('<div class="chart-card"><h3>风险加权资产占用</h3>', unsafe_allow_html=True)
        rwa_view = view.groupby("产品简称", as_index=False)["表内风险加权资产（亿元）"].sum()
        if alt is not None:
            chart = (
                alt.Chart(rwa_view)
                .mark_arc(innerRadius=56, outerRadius=128)
                .encode(
                    theta="表内风险加权资产（亿元）:Q",
                    color=alt.Color("产品简称:N"),
                    tooltip=["产品简称:N", alt.Tooltip("表内风险加权资产（亿元）:Q", format=",.2f")],
                )
                .properties(height=335)
            )
            st_altair(chart)
        else:
            st.dataframe(rwa_view, hide_index=True)
        st.markdown("</div>", unsafe_allow_html=True)

    st.subheader("资产底盘明细")
    columns = ["日期显示", "来源", "票据类型", "产品简称", "期限", "余额（亿元）", "平均买入利率（%）", "表内风险加权资产（亿元）"]
    st.dataframe(
        view[columns].sort_values(["产品简称", "期限排序"]).style.format(
            {
                "余额（亿元）": dynamic_number,
                "平均买入利率（%）": "{:.2f}",
                "表内风险加权资产（亿元）": dynamic_number,
            }
        ),
        hide_index=True,
        width="stretch",
    )


def render_pnl_page(daily: pd.DataFrame) -> None:
    st.title("收益归因")
    if daily.empty:
        st.warning("缺少每日汇总文件。")
        return
    components = pnl_components(daily, include_cash=False)
    render_metric_row(
        [
            ("综合收益", amount_yi(total_business_return_yi(daily)), "六项勾稽口径；本页五项不含现金收支"),
            ("票据利息收入", amount_yi(float(components.loc[components["收益项目"] == "票据利息收入", "金额（亿元）"].sum())), None),
            ("票据买卖价差", amount_yi(float(components.loc[components["收益项目"] == "票据买卖价差", "金额（亿元）"].sum())), "取非息净收入数"),
            ("票据利息支出", amount_yi(float(components.loc[components["收益项目"] == "票据利息支出", "金额（亿元）"].sum())), "负值列示"),
            ("票据浮盈变动", amount_yi(float(components.loc[components["收益项目"] == "票据浮盈变动", "金额（亿元）"].sum())), None),
        ],
        columns=5,
    )

    st.subheader("逐日累计收益路径")
    path = daily[
        [
            "日期",
            "累计综合收益（亿元）",
            "累计票据利息收入（亿元）",
            "累计票据买卖价差（亿元）",
            "累计票据利息支出（亿元）",
            "累计票据浮盈变动（亿元）",
        ]
    ].copy()
    path = path.rename(
        columns={
            "累计综合收益（亿元）": "综合收益",
            "累计票据利息收入（亿元）": "票据利息收入",
            "累计票据买卖价差（亿元）": "票据买卖价差",
            "累计票据利息支出（亿元）": "票据利息支出",
            "累计票据浮盈变动（亿元）": "票据浮盈变动",
        }
    )
    long = path.melt("日期", var_name="收益项目", value_name="金额（亿元）")
    if alt is not None:
        base = alt.Chart(long).encode(
            x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
            y=alt.Y("金额（亿元）:Q"),
            color=alt.Color(
                "收益项目:N",
                scale=alt.Scale(
                    domain=["综合收益", "票据利息收入", "票据买卖价差", "票据利息支出", "票据浮盈变动"],
                    range=[JADE, BLUE, AMBER, RED, PURPLE],
                ),
            ),
            tooltip=[
                alt.Tooltip("日期:T", format="%y/%m/%d"),
                "收益项目:N",
                alt.Tooltip("金额（亿元）:Q", format=",.4f"),
            ],
        )
        normal = base.transform_filter(alt.datum["收益项目"] != "综合收益").mark_line(strokeWidth=1.8, opacity=0.75)
        highlight = base.transform_filter(alt.datum["收益项目"] == "综合收益").mark_line(strokeWidth=3.8)
        st.markdown('<div class="chart-card"><h3>综合收益 Highlight，其余项目为归因项</h3>', unsafe_allow_html=True)
        st_altair((normal + highlight).properties(height=360))
        st.markdown("</div>", unsafe_allow_html=True)
    else:
        st.line_chart(path.set_index("日期"))

    st.subheader("每日收益明细")
    detail = daily[
        [
            "日期显示",
            "当日综合收益（亿元）",
            "当日票据利息收入（万元）",
            "当日非息净收入（万元）",
            "当日票据利息支出（亿元）",
            "当日浮盈变化（万元）",
        ]
    ].copy()
    detail["当日票据利息收入（亿元）"] = detail["当日票据利息收入（万元）"] / 10_000.0
    detail["当日票据买卖价差（亿元）"] = detail["当日非息净收入（万元）"] / 10_000.0
    detail["当日票据浮盈变动（亿元）"] = detail["当日浮盈变化（万元）"] / 10_000.0
    detail = detail[
        [
            "日期显示",
            "当日综合收益（亿元）",
            "当日票据利息收入（亿元）",
            "当日票据买卖价差（亿元）",
            "当日票据利息支出（亿元）",
            "当日票据浮盈变动（亿元）",
        ]
    ].rename(
        columns={
            "当日综合收益（亿元）": "综合收益",
            "当日票据利息收入（亿元）": "票据利息收入",
            "当日票据买卖价差（亿元）": "票据买卖价差",
            "当日票据利息支出（亿元）": "票据利息支出",
            "当日票据浮盈变动（亿元）": "票据浮盈变动",
        }
    )
    st.dataframe(
        detail.style.format(
            {
                "综合收益": dynamic_number,
                "票据利息收入": dynamic_number,
                "票据买卖价差": dynamic_number,
                "票据利息支出": dynamic_number,
                "票据浮盈变动": dynamic_number,
            }
        ),
        hide_index=True,
        width="stretch",
    )


def render_scenario_page(daily: pd.DataFrame) -> None:
    st.title("场景与约束")
    st.markdown(
        '<div class="section-note">参数在 UI 上可编辑，但不会在页面刷新时自动触发跑批。正式生产建议由后台任务队列执行求解，UI 只负责提交、查询状态和展示结果。</div>',
        unsafe_allow_html=True,
    )
    saved = load_ui_runtime_config()

    st.subheader("日期与目标函数")
    c1, c2, c3, c4 = st.columns(4)
    baseline_date = c1.date_input("基准日期", value=saved.start_date)
    decision_start = c2.date_input("决策开始日期", value=STANDARD_DECISION_DATE)
    evaluation_end = c3.date_input("收益评价截止日", value=saved.evaluation_end or STANDARD_EVALUATION_END)
    selected_objective = c4.selectbox(
        "目标函数",
        objective_mode_options(),
        index=objective_label_index(saved.objective_mode),
    )
    objective_mode = objective_mode_from_label(selected_objective)

    st.subheader("规模与日交易限额")
    s1, s2, s3, s4 = st.columns(4)
    horizon_days = s1.number_input("无截止日时备用窗口（天）", min_value=1, max_value=365, value=int(saved.horizon_days), step=1)
    total_scale = s2.number_input("总规模上限（亿元）", min_value=0.0, value=saved.total_scale / YUAN_PER_YI, step=10.0)
    daily_buy_limit = s3.number_input("每日转贴买入限额（亿元）", min_value=0.0, value=saved.daily_buy_limit / YUAN_PER_YI, step=1.0)
    daily_sell_limit = s4.number_input("每日卖出限额（亿元）", min_value=0.0, value=saved.daily_sell_limit / YUAN_PER_YI, step=1.0)

    if evaluation_end < baseline_date:
        st.error("收益评价截止日不得早于基准日期。")
        return

    st.subheader("月末余额硬约束")
    edited_month_targets = st.data_editor(
        month_target_rows(saved, baseline_date, evaluation_end),
        hide_index=True,
        width="stretch",
        disabled=["月末日期", "_date"],
        column_config={"_date": None},
        key="scenario_month_targets",
    )

    st.subheader("逐月非息收入最小值")
    edited_non_interest = st.data_editor(
        non_interest_rows(saved, baseline_date, evaluation_end),
        hide_index=True,
        width="stretch",
        disabled=["月末日期", "_date"],
        column_config={"_date": None},
        key="scenario_non_interest_targets",
    )

    st.subheader("季末硬约束开关")
    k1, k2, k3, k4 = st.columns(4)
    enable_on_rwa = k1.checkbox("表内RWA上限", value=saved.on_balance_rwa_limit is not None)
    on_rwa = k1.number_input("表内RWA上限（亿元）", min_value=0.0, value=(saved.on_balance_rwa_limit or 0.0) / YUAN_PER_YI, disabled=not enable_on_rwa)
    enable_off_rwa = k2.checkbox("表外RWA上限", value=saved.off_balance_rwa_limit is not None)
    off_rwa = k2.number_input("表外RWA上限（亿元）", min_value=0.0, value=(saved.off_balance_rwa_limit or 0.0) / YUAN_PER_YI, disabled=not enable_off_rwa)
    enable_total_rwa = k3.checkbox("表内外RWA总上限", value=saved.total_rwa_limit is not None)
    total_rwa = k3.number_input("表内外RWA总上限（亿元）", min_value=0.0, value=(saved.total_rwa_limit or 0.0) / YUAN_PER_YI, disabled=not enable_total_rwa)
    enable_key = k4.checkbox("重点领域最低余额", value=saved.key_sector_minimum is not None)
    key_minimum = k4.number_input("重点领域最低余额（亿元）", min_value=0.0, value=(saved.key_sector_minimum or 0.0) / YUAN_PER_YI, disabled=not enable_key)

    config = RuntimeConfig(
        start_date=baseline_date,
        horizon_days=int(horizon_days),
        evaluation_end=evaluation_end,
        total_scale=total_scale * YUAN_PER_YI,
        month_end_balance=None,
        month_end_balance_schedule=schedule_from_editor(edited_month_targets, "目标余额（亿元）"),
        monthly_non_interest_minimum_schedule=schedule_from_editor(edited_non_interest, "非息收入最小值（亿元）"),
        objective_mode=objective_mode,
        on_balance_rwa_limit=on_rwa * YUAN_PER_YI if enable_on_rwa else None,
        off_balance_rwa_limit=off_rwa * YUAN_PER_YI if enable_off_rwa else None,
        total_rwa_limit=total_rwa * YUAN_PER_YI if enable_total_rwa else None,
        daily_buy_limit=daily_buy_limit * YUAN_PER_YI,
        daily_sell_limit=daily_sell_limit * YUAN_PER_YI,
        key_sector_minimum=key_minimum * YUAN_PER_YI if enable_key else None,
        spread_weight=saved.spread_weight,
        remaining_term_weight=saved.remaining_term_weight,
        rwa_penalty_weight=saved.rwa_penalty_weight,
    )

    p1, p2 = st.columns([1, 2])
    if p1.button("保存参数", type="primary"):
        try:
            save_runtime_config(config_database(), config)
            st.success("参数已保存到 SQLite；CLI、烟测脚本和后续跑批会读取同一版本。")
        except Exception as exc:
            st.error(f"参数保存失败：{exc}")
    with p2:
        st.dataframe(pd.DataFrame(constraint_summary_rows(config)), hide_index=True, width="stretch")

    st.subheader("月末余额硬约束校验")
    checks = month_end_check(daily)
    st.dataframe(
        checks.style.format(
            {
                "目标余额（亿元）": dynamic_number,
                "实际余额（亿元）": dynamic_number,
                "偏差（亿元）": dynamic_number,
            }
        ),
        hide_index=True,
        width="stretch",
    )

    st.subheader("状态查询与主动调批")
    jobs = list_solver_jobs(APP_ROOT / "jobs")
    current_job = current_solver_job(jobs)
    s1, s2, s3 = st.columns([1, 1, 1.2])
    s1.metric("当前任务状态", current_job.status if current_job else "无任务")
    s2.metric("测算周期", f"{current_job.horizon_days}D" if current_job and current_job.horizon_days else "-")
    s3.metric("求解器", "MindOpt / IPM / 16 threads")
    if current_job:
        st.caption(solver_job_label(current_job))
    st.code(
        "python scripts\\mindopt_job_runner.py start/status/finalize/diagnose-iis --job-dir jobs\\...",
        language="powershell",
    )
    if st.button("提交后台跑批任务", type="primary"):
        try:
            save_runtime_config(config_database(), config)
            timestamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")
            submission = JobSubmission(
                database=APP_ROOT / "data" / "strategy_1231_v2_reimport.sqlite",
                standard_db=APP_ROOT / "data" / f"strategy_1231_job_{timestamp}_{int(horizon_days)}d.sqlite",
                report_dir=APP_ROOT / "standard_answer" / f"reports_job_{timestamp}_{int(horizon_days)}d",
                horizon_days=int(horizon_days),
                start_date=baseline_date.isoformat(),
                evaluation_end=evaluation_end.isoformat(),
            )
            job = submit_solver_job(APP_ROOT, submission)
            st.session_state["selected_solver_job_dir"] = str(job.job_dir)
            st.success(f"已提交后台任务：{job.job_id}")
        except Exception as exc:
            st.error(f"提交后台任务失败：{exc}")
    if st.button("查询任务状态"):
        if current_job is None:
            st.info("暂无任务。")
        else:
            st.info(f"{current_job.job_id}：{current_job.status}")
    a1, a2 = st.columns(2)
    if a1.button("固化当前任务结果"):
        if current_job is None:
            st.warning("请先选择一个任务。")
        else:
            completed = run_job_runner_command(current_job.job_dir, "finalize")
            if completed.returncode == 0:
                st.success("结果已写入 SQLite 并生成报表。")
                st.code(completed.stdout, language="json")
            else:
                st.error("结果固化失败。")
                st.code(completed.stderr or completed.stdout, language="text")
    if a2.button("运行 IIS 冲突约束诊断"):
        if current_job is None:
            st.warning("请先选择一个任务。")
        else:
            completed = run_job_runner_command(current_job.job_dir, "diagnose-iis")
            if completed.returncode == 0:
                st.success("IIS 诊断完成。")
                st.code(completed.stdout, language="json")
            else:
                st.error("IIS 诊断失败。")
                st.code(completed.stderr or completed.stdout, language="text")

    st.subheader("最小松弛诊断模型（建议输出设计）")
    slack_design = pd.DataFrame(
        [
            {"约束": "月末余额", "最小需放松": "0 亿元", "建议": "当前标准答案已完全满足，无需应急调仓"},
            {"约束": "表内RWA", "最小需放松": "待配置上限后计算", "建议": "若不可行，优先卖出高RWA商票或补充低RWA银票"},
            {"约束": "表外RWA", "最小需放松": "待配置上限后计算", "建议": "若不可行，减少直贴商票卖断或提前压降表外风险"},
            {"约束": "重点领域", "最小需放松": "待配置目标后计算", "建议": "若不可行，补充重点领域直贴流入或降低卖出"},
        ]
    )
    st.dataframe(slack_design, hide_index=True, width="stretch")
    st.markdown(
        '<div class="note-card">正式模型不自动放松硬约束；诊断模型只回答“至少要放松多少才可行”，并输出应急调仓建议，等待人工审批。</div>',
        unsafe_allow_html=True,
    )


def render_audit_page() -> None:
    st.title("审计与下载")
    report_dir = standard_report_dir()
    files = [
        ("综合收益报告", report_dir / REPORT_FILE),
        ("每日汇总CSV", report_dir / DAILY_FILE),
        ("产品期限流量CSV", report_dir / FLOW_FILE),
        ("产品期限余额CSV", report_dir / BALANCE_FILE),
        ("完整操作明细CSV", report_dir / DETAIL_FILE),
    ]
    file_rows = []
    for label, path in files:
        file_rows.append(
            {
                "材料": label,
                "文件名": path.name,
                "大小（MB）": round(path.stat().st_size / 1024 / 1024, 3) if path.exists() else None,
                "状态": "可用" if path.exists() else "缺失",
            }
        )
    st.dataframe(pd.DataFrame(file_rows), hide_index=True, width="stretch")

    with st.expander("查看综合收益报告", expanded=False):
        report_path = report_dir / REPORT_FILE
        text = read_text_cached(str(report_path), mtime_ns(report_path))
        st.markdown(text or "未找到综合收益报告。")

    st.subheader("按需加载逐日操作明细")
    if "load_detail" not in st.session_state:
        st.session_state.load_detail = False
    if st.button("加载完整操作明细用于筛选", type="primary"):
        st.session_state.load_detail = True
    if st.session_state.load_detail:
        detail = load_operation_details()
        if detail.empty:
            st.warning("未找到逐日操作明细。")
        else:
            min_day = detail["日期"].min().date()
            max_day = detail["日期"].max().date()
            c1, c2, c3 = st.columns(3)
            start = c1.date_input("明细开始日期", value=min_day, min_value=min_day, max_value=max_day)
            end = c2.date_input("明细结束日期", value=min(max_day, min_day), min_value=min_day, max_value=max_day)
            actions = sorted(detail["操作"].dropna().unique())
            selected_actions = c3.multiselect("操作", actions, default=actions)
            view = filtered_date_range(detail, start, end)
            view = view[view["操作"].isin(selected_actions)].copy()
            st.caption(f"当前筛选 {len(view):,} 行；页面展示前 2,000 行。")
            st.dataframe(view.head(2000), hide_index=True, width="stretch")

    st.subheader("下载材料")
    prepare = st.checkbox("准备下载文件")
    if prepare:
        for label, path in files:
            if not path.exists():
                continue
            st.download_button(
                label=f"下载：{label}",
                data=read_bytes_cached(str(path), mtime_ns(path)),
                file_name=path.name,
                mime="text/csv" if path.suffix.lower() == ".csv" else "text/markdown",
            )


def render_retro_page(daily: pd.DataFrame) -> None:
    st.title("实际回溯比对")
    st.markdown(
        '<div class="section-note">预留给每日科目借贷发生额和余额。上传后可比较实际银票/商票买卖规模与最优策略在总量口径上的差异。</div>',
        unsafe_allow_html=True,
    )
    uploaded = st.file_uploader("上传实际发生额/余额 CSV 或 Excel", type=["csv", "xlsx", "xls"])
    if uploaded is None:
        st.info("等待实际科目余额和借贷发生额文件。当前先展示标准答案票据余额路径。")
        if not daily.empty and alt is not None:
            chart = (
                alt.Chart(daily)
                .mark_line(color=JADE, strokeWidth=2.8)
                .encode(
                    x=alt.X("日期:T", axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
                    y=alt.Y("票据余额（亿元）:Q", scale=alt.Scale(zero=False)),
                    tooltip=[alt.Tooltip("日期:T", format="%y/%m/%d"), alt.Tooltip("票据余额（亿元）:Q", format=",.2f")],
                )
                .properties(height=320)
            )
            st_altair(chart)
        return
    try:
        actual = pd.read_csv(uploaded) if uploaded.name.lower().endswith(".csv") else pd.read_excel(uploaded)
    except Exception as exc:
        st.error(f"文件读取失败：{exc}")
        return
    st.dataframe(actual.head(200), hide_index=True, width="stretch")
    st.success("文件已读取。下一步将按字段字典映射：日期、银票余额、商票余额、借方发生额、贷方发生额。")


def render_manual_page() -> None:
    st.title("使用手册")
    st.markdown(
        """
        ### 推荐阅读路径

        1. **票据最优策略模拟驾驶舱**：先看基准日底盘、未来余额路径、综合收益和接下来两周怎么动。
        2. **未来最优策略**：按日期、产品筛选，查看总体规模收益、四大产品买卖到期、分期限产品规模。
        3. **资产结构变迁**：选择某一日，查看产品、期限、平均利率和表内RWA结构。
        4. **收益归因**：核对综合收益、票据利息收入、票据买卖价差、票据利息支出、票据浮盈变动。
        5. **场景与约束**：编辑月末余额目标、季末约束开关，查询跑批状态和最小松弛诊断建议。
        6. **审计与下载**：下载标准答案报告和 CSV；完整操作明细按需加载，避免拖慢页面。

        ### 关键口径

        - 金额单位统一为 **亿元**；大于100不保留小数，10—100保留1位，10以内保留2位。
        - 利率统一展示为 **%**，保留两位小数。
        - 日期统一展示为 **yy/mm/dd**。
        - 业务综合收益按六项勾稽：票据利息收入 + 票据非息净收入 - 票据利息支出 + 票据浮盈变动 + 现金利息收入 - 现金利息支出。
        - 本页为展示版，不会因为刷新页面而重新启动 MindOpt 长任务。
        """
    )


def clean_daily_view(daily: pd.DataFrame) -> pd.DataFrame:
    if daily.empty:
        return pd.DataFrame()
    output = pd.DataFrame(
        {
            "date": pd.to_datetime(daily.iloc[:, 0]),
            "active_buy": clean_numeric(daily.iloc[:, 1]),
            "passive_direct": clean_numeric(daily.iloc[:, 2]),
            "passive_transfer_commercial": clean_numeric(daily.iloc[:, 3]),
            "transfer_sell": clean_numeric(daily.iloc[:, 4]),
            "balance": clean_numeric(daily.iloc[:, 5]),
            "daily_interest_income_wan": clean_numeric(daily.iloc[:, 6]),
            "daily_interest_expense_wan": clean_numeric(daily.iloc[:, 8]),
            "daily_non_interest_wan": clean_numeric(daily.iloc[:, 10]),
            "daily_fv_change_wan": clean_numeric(daily.iloc[:, 11]),
            "date_label": daily.iloc[:, 18].astype(str),
            "cum_interest_income": clean_numeric(daily.iloc[:, 20]),
            "cum_spread": clean_numeric(daily.iloc[:, 21]),
            "cum_fv_change": clean_numeric(daily.iloc[:, 22]),
            "cum_cash_interest_income": clean_numeric(daily.iloc[:, 23]),
            "cum_cash_interest_expense": clean_numeric(daily.iloc[:, 24]),
            "cum_total_return": clean_numeric(daily.iloc[:, 25]),
            "cum_bill_interest_expense": clean_numeric(daily.iloc[:, 26]),
            "daily_total_return": clean_numeric(daily.iloc[:, 27]),
        }
    )
    output["net_operation"] = (
        output["active_buy"]
        + output["passive_direct"]
        + output["passive_transfer_commercial"]
        - output["transfer_sell"]
    )
    return output


def clean_flow_view(flow: pd.DataFrame) -> pd.DataFrame:
    if flow.empty:
        return pd.DataFrame()
    return pd.DataFrame(
        {
            "date": pd.to_datetime(flow.iloc[:, 0]),
            "source": flow.iloc[:, 1].astype(str),
            "bill_type": flow.iloc[:, 2].astype(str),
            "product": flow.iloc[:, 3].astype(str),
            "tenor": flow.iloc[:, 4].astype(str),
            "buy": clean_numeric(flow.iloc[:, 5]),
            "buy_rate": clean_numeric(flow.iloc[:, 6]),
            "maturity": clean_numeric(flow.iloc[:, 7]),
            "maturity_rate": clean_numeric(flow.iloc[:, 8]),
            "sell": clean_numeric(flow.iloc[:, 9]),
            "sell_rate": clean_numeric(flow.iloc[:, 10]),
            "market_rate": clean_numeric(flow.iloc[:, 11]),
            "date_label": flow.iloc[:, 12].astype(str),
            "product_short": flow.iloc[:, 13].astype(str),
            "tenor_order": clean_numeric(flow.iloc[:, 14]).fillna(999).astype(int),
        }
    )


def clean_balance_view(balance: pd.DataFrame) -> pd.DataFrame:
    if balance.empty:
        return pd.DataFrame()
    return pd.DataFrame(
        {
            "date": pd.to_datetime(balance.iloc[:, 0]),
            "source": balance.iloc[:, 1].astype(str),
            "bill_type": balance.iloc[:, 2].astype(str),
            "product": balance.iloc[:, 3].astype(str),
            "tenor": balance.iloc[:, 4].astype(str),
            "balance": clean_numeric(balance.iloc[:, 5]),
            "avg_rate": clean_numeric(balance.iloc[:, 6]),
            "date_label": balance.iloc[:, 7].astype(str),
            "product_short": balance.iloc[:, 8].astype(str),
            "tenor_order": clean_numeric(balance.iloc[:, 9]).fillna(999).astype(int),
            "rwa": clean_numeric(balance.iloc[:, 10]),
            "remaining_days": clean_numeric(balance.iloc[:, 11]),
        }
    )


def future_status_context() -> tuple[str, str, str, str, str]:
    run = load_standard_run()
    job_dir = selected_solver_job_dir()
    jobs = list_solver_jobs(APP_ROOT / "jobs")
    job = current_solver_job(jobs)
    status = job.status if job else ("OPTIMAL" if not run.empty else "UNKNOWN")
    horizon = f"{job.horizon_days}D" if job and job.horizon_days else "181D"
    objective = "-"
    if not run.empty:
        objective = amount_yi(standard_objective_yi(run))
    version = job.job_id if job else (job_dir.name if job_dir else "standard-answer")
    return (
        BASE_DATE.strftime("%Y-%m-%d"),
        STANDARD_EVALUATION_END.strftime("%Y-%m-%d"),
        status,
        horizon,
        f"{version} / {objective}",
    )


def baseline_metric_values(baseline: dict[str, float | str]) -> dict[str, float]:
    values = [value for value in baseline.values() if isinstance(value, (int, float))]
    while len(values) < 5:
        values.append(0.0)
    return {
        "balance": float(values[0]),
        "avg_rate": float(values[1]),
        "avg_days": float(values[2]),
        "rwa": float(values[3]),
        "opening_fv": float(values[4]),
    }


def metric_tile(label: str, value: str, note: str = "") -> str:
    note_html = f'<div class="kpi-note">{note}</div>' if note else ""
    return (
        '<div class="kpi-tile">'
        f'<div class="kpi-label">{label}</div>'
        f'<div class="kpi-value">{value}</div>'
        f'{note_html}'
        '</div>'
    )


def weighted_average_rate_for_day(balance: pd.DataFrame, target_day: date | None = None) -> float | None:
    if balance.empty:
        return None
    if target_day is None:
        target_day = balance["date"].max().date()
    view = balance[balance["date"].dt.date == target_day].copy()
    if view.empty:
        return None
    weights = clean_numeric(view["balance"]).fillna(0.0)
    rates = clean_numeric(view["avg_rate"]).fillna(0.0)
    total_weight = float(weights.sum())
    if abs(total_weight) < 1e-9:
        return None
    return float((rates * weights).sum() / total_weight)


def render_future_overview(daily: pd.DataFrame, flow: pd.DataFrame, balance: pd.DataFrame) -> None:
    d = clean_daily_view(daily)
    b = clean_balance_view(balance)
    if d.empty:
        st.warning("未找到策略结果数据。")
        return
    baseline_date, target_date, status, horizon, version = future_status_context()
    baseline = load_baseline_overview_from_db(
        str(standard_db_path()),
        mtime_ns(standard_db_path()),
        BASE_DATE,
    )
    baseline_values = baseline_metric_values(baseline)
    last = d.iloc[-1]
    terminal_rwa_value = 0.0
    terminal_avg_rate = None
    if not b.empty:
        latest_balance = b[b["date"].dt.date == b["date"].max().date()]
        terminal_rwa_value = float(latest_balance["rwa"].sum())
        terminal_avg_rate = weighted_average_rate_for_day(b, b["date"].max().date())

    st.markdown(
        f"""
        <div class="new-hero">
          <div>
            <div class="eyebrow">站在现在看未来</div>
            <h1>票据策略驾驶舱</h1>
            <p>从基准日资产底盘出发，跟踪未来经营路线、近端交易动作、约束状态和收益归因。</p>
          </div>
          <div class="status-stack">
            <span>基准日 <strong>{baseline_date}</strong></span>
            <span>测算目标日 <strong>{target_date}</strong></span>
            <span>求解 <strong>{status}</strong></span>
            <span>周期 <strong>{horizon}</strong></span>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="kpi-grid">'
        + metric_tile("基准日余额", amount_yi(baseline_values["balance"]))
        + metric_tile("基准日 RWA", amount_yi(baseline_values["rwa"]))
        + metric_tile("基准日平均利率", pct(baseline_values["avg_rate"]))
        + metric_tile("目标日余额", amount_yi(last["balance"]))
        + metric_tile("目标日 RWA", amount_yi(terminal_rwa_value))
        + metric_tile("目标日平均利率", pct(terminal_avg_rate))
        + "</div>",
        unsafe_allow_html=True,
    )

    st.markdown('<div class="future-overview-grid">', unsafe_allow_html=True)
    st.markdown('<section class="future-section route-section"><h3>未来经营路线总览</h3></section>', unsafe_allow_html=True)
    render_future_route_chart(d)

    top_left, top_right = st.columns([1.0, 1.0])
    with top_left:
        st.markdown("### 最近 3 天交易策略")
        render_action_preview(d.head(3))
    with top_right:
        st.markdown("### 本周经营策略")
        render_week_strategy(d.head(7))

    st.markdown('<section class="future-section income-section"><h3>收益情况</h3></section>', unsafe_allow_html=True)
    render_income_cards(d)

    st.markdown("</div>", unsafe_allow_html=True)


def render_future_route_chart(d: pd.DataFrame) -> None:
    if alt is None:
        st.line_chart(d.set_index("date")[["balance", "cum_total_return"]])
        return
    balance_line = (
        alt.Chart(d)
        .mark_line(color=JADE, strokeWidth=3)
        .encode(
            x=alt.X(
                "date:T",
                axis=alt.Axis(orient="top", title=None, format="%y/%m/%d", labelAngle=0, labelFlush=False),
            ),
            y=alt.Y("balance:Q", title="余额/亿元", scale=alt.Scale(zero=False)),
            tooltip=[alt.Tooltip("date:T", title="日期", format="%Y-%m-%d"), alt.Tooltip("balance:Q", title="余额", format=",.2f")],
        )
        .properties(height=210, width="container")
    )
    ops = d[["date", "active_buy", "passive_direct", "passive_transfer_commercial", "transfer_sell"]].melt(
        "date", var_name="operation", value_name="amount"
    )
    ops["operation"] = ops["operation"].map(
        {
            "active_buy": "主动买入",
            "passive_direct": "被动直贴",
            "passive_transfer_commercial": "被动商票转贴",
            "transfer_sell": "转贴卖出",
        }
    )
    ops.loc[ops["operation"].eq("转贴卖出"), "amount"] *= -1
    bars = (
        alt.Chart(ops)
        .mark_bar()
        .encode(
            x=alt.X(
                "date:T",
                axis=alt.Axis(orient="top", title=None, format="%y/%m/%d", labelAngle=0, labelFlush=False),
            ),
            y=alt.Y("amount:Q", title="买入为正/卖出为负"),
            color=alt.Color(
                "operation:N",
                scale=alt.Scale(range=[BLUE, JADE, AMBER, RED]),
                legend=alt.Legend(title=None, columns=2),
            ),
            tooltip=[alt.Tooltip("date:T", title="日期", format="%Y-%m-%d"), "operation:N", alt.Tooltip("amount:Q", title="金额", format=",.2f")],
        )
        .properties(height=245, width="container")
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#233142", strokeWidth=1.5).encode(y="y:Q")
    st_altair(alt.vconcat(balance_line, bars + zero).resolve_scale(x="shared").properties(padding={"right": 34}))


def render_action_preview(view: pd.DataFrame) -> None:
    for _, row in view.iterrows():
        lines = [
            ("主动买入", row["active_buy"]),
            ("被动直贴", row["passive_direct"]),
            ("被动商票转贴", row["passive_transfer_commercial"]),
            ("转贴卖出", row["transfer_sell"]),
        ]
        line_html = "".join(
            f'<div class="mini-line"><span>{name}</span><strong>{amount_yi(value)}</strong></div>'
            for name, value in lines
            if abs(float(value)) > 1e-9
        )
        if not line_html:
            line_html = '<div class="mini-muted">当日无主要交易动作</div>'
        st.markdown(
            f"""
            <div class="mini-card compact">
              <div class="mini-title">{row['date_label']}</div>
              {line_html}
            </div>
            """,
            unsafe_allow_html=True,
        )


def render_week_strategy(view: pd.DataFrame) -> None:
    values = {
        "主动买入": float(view["active_buy"].sum()),
        "被动直贴": float(view["passive_direct"].sum()),
        "被动商票转贴": float(view["passive_transfer_commercial"].sum()),
        "转贴卖出": float(view["transfer_sell"].sum()),
        "净增减": float(view["net_operation"].sum()),
    }
    st.markdown(
        '<div class="mini-card">'
        + "".join(
            f'<div class="mini-line"><span>{name}</span><strong>{amount_yi(value)}</strong></div>'
            for name, value in values.items()
        )
        + "</div>",
        unsafe_allow_html=True,
    )


def render_income_cards(d: pd.DataFrame) -> None:
    last = d.iloc[-1]
    main_card = (
        '<div class="income-card primary income-card-main">'
        '<div class="income-label">综合收益</div>'
        f'<div class="income-value">{amount_yi(float(last["cum_total_return"]))}</div>'
        '</div>'
    )
    rows = [
        ("票据利息收入", last["cum_interest_income"]),
        ("票据买卖价差", last["cum_spread"]),
        ("票据利息支出", last["cum_bill_interest_expense"]),
        ("票据浮盈变化", last["cum_fv_change"]),
        ("资金利息收入", last["cum_cash_interest_income"]),
        ("资金利息支出", last["cum_cash_interest_expense"]),
    ]
    cards = []
    for label, value in rows:
        cards.append(
            '<div class="income-card">'
            f'<div class="income-label">{label}</div>'
            f'<div class="income-value">{amount_yi(float(value))}</div>'
            '</div>'
        )
    st.markdown(
        '<div class="income-card-grid">'
        + main_card
        + '<div class="income-card-side-grid">'
        + "".join(cards)
        + "</div></div>",
        unsafe_allow_html=True,
    )


def render_daily_action_chart(view: pd.DataFrame) -> None:
    if view.empty:
        st.info("未来动作数据为空。")
        return
    chart_frame = view[["date", "active_buy", "passive_direct", "passive_transfer_commercial", "transfer_sell"]].melt(
        "date",
        var_name="operation",
        value_name="amount",
    )
    chart_frame["operation"] = chart_frame["operation"].map(
        {
            "active_buy": "主动买入",
            "passive_direct": "被动直贴",
            "passive_transfer_commercial": "被动商票转贴",
            "transfer_sell": "转贴卖出",
        }
    )
    chart_frame.loc[chart_frame["operation"].eq("转贴卖出"), "amount"] *= -1
    chart_frame = chart_frame[chart_frame["amount"].abs() > 1e-9]
    if chart_frame.empty:
        st.info("未来 14 天暂无主要交易动作。")
        return
    if alt is None:
        table = chart_frame.pivot_table(index="date", columns="operation", values="amount", aggfunc="sum").fillna(0)
        st.bar_chart(table)
        return
    bars = (
        alt.Chart(chart_frame)
        .mark_bar()
        .encode(
            x=alt.X("date:T", axis=alt.Axis(title=None, format="%y/%m/%d", labelAngle=0, labelFlush=False)),
            y=alt.Y("amount:Q", title="买入为正/卖出为负（亿元）"),
            color=alt.Color(
                "operation:N",
                scale=alt.Scale(range=[BLUE, JADE, AMBER, RED]),
                legend=alt.Legend(title=None, columns=2),
            ),
            tooltip=[
                alt.Tooltip("date:T", title="日期", format="%Y-%m-%d"),
                "operation:N",
                alt.Tooltip("amount:Q", title="金额", format=",.2f"),
            ],
        )
        .properties(height=300, width="container")
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(color="#233142", strokeWidth=1.2).encode(y="y:Q")
    st_altair(bars + zero)


def render_clean_income_chart(d: pd.DataFrame) -> None:
    last = d.iloc[-1]
    frame = pd.DataFrame(
        [
            {"item": "利息收入", "amount": last["cum_interest_income"]},
            {"item": "买卖价差", "amount": last["cum_spread"]},
            {"item": "浮盈变化", "amount": last["cum_fv_change"]},
            {"item": "综合收益", "amount": last["cum_total_return"]},
        ]
    )
    if alt is None:
        st.dataframe(frame, hide_index=True)
        return
    frame["direction"] = frame["amount"].map(lambda value: "正贡献" if value >= 0 else "负贡献")
    chart = (
        alt.Chart(frame)
        .mark_bar(cornerRadiusTopLeft=5, cornerRadiusTopRight=5)
        .encode(
            x=alt.X("item:N", title=None, sort=None, axis=alt.Axis(labelAngle=0)),
            y=alt.Y("amount:Q", title="亿元"),
            color=alt.Color("direction:N", scale=alt.Scale(domain=["正贡献", "负贡献"], range=[JADE, RED]), legend=None),
            tooltip=["item:N", alt.Tooltip("amount:Q", title="金额", format=",.2f")],
        )
        .properties(height=280)
    )
    st_altair(chart)


def render_future_detail(daily: pd.DataFrame, flow: pd.DataFrame, balance: pd.DataFrame) -> None:
    d = clean_daily_view(daily)
    f = clean_flow_view(flow)
    b = clean_balance_view(balance)
    if d.empty or f.empty:
        st.warning("未找到策略明细数据。")
        return
    st.markdown("## 详细展示")
    min_day = d["date"].min().date()
    max_day = d["date"].max().date()
    filter_cols = st.columns([1.1, 1.6, 1.5, 0.8])
    start = filter_cols[0].date_input("开始日期", value=min_day, min_value=min_day, max_value=max_day)
    end = filter_cols[0].date_input("结束日期", value=max_day, min_value=min_day, max_value=max_day)
    products = sorted(f["product_short"].dropna().unique())
    selected_products = filter_cols[1].multiselect("产品", products, default=products)
    tenor_order_values = ["O/N", "1M", "2M", "3M", "4M", "5M", "6M"]
    available_tenors = [tenor for tenor in tenor_order_values if tenor in set(f["tenor"])]
    other_tenors = [tenor for tenor in sorted(f["tenor"].dropna().unique()) if tenor not in available_tenors]
    selected_tenors = filter_cols[2].multiselect("期限", available_tenors + other_tenors, default=available_tenors + other_tenors)
    grain = filter_cols[3].selectbox("粒度", ["按日", "按周", "按月"], index=0)

    date_mask = (d["date"].dt.date >= start) & (d["date"].dt.date <= end)
    d_view = d[date_mask].copy()
    f_view = f[
        (f["date"].dt.date >= start)
        & (f["date"].dt.date <= end)
        & (f["product_short"].isin(selected_products))
        & (f["tenor"].isin(selected_tenors))
    ].copy()
    b_view = b[
        (b["date"].dt.date >= start)
        & (b["date"].dt.date <= end)
        & (b["product_short"].isin(selected_products))
        & (b["tenor"].isin(selected_tenors))
    ].copy()

    st.markdown(
        '<div class="kpi-grid tight">'
        + metric_tile("当前主要假设", "实际+预测曲线", "直贴加点允许为负，重点领域/风险权重由近30天估计")
        + metric_tile("区间主动买入", amount_yi(float(d_view["active_buy"].sum())), "最优策略")
        + metric_tile("区间转贴卖出", amount_yi(float(d_view["transfer_sell"].sum())), "全口径卖出")
        + metric_tile("区间收益", amount_yi(float(d_view["daily_total_return"].sum())), "经营展示口径")
        + "</div>",
        unsafe_allow_html=True,
    )

    st.markdown('<div class="chart-card"><h3>具体情况：各产品 / 分期限每日买入、卖出、到期</h3>', unsafe_allow_html=True)
    render_product_tenor_flow(f_view, grain)
    st.markdown("</div>", unsafe_allow_html=True)

    left, right = st.columns([1.2, 1.0])
    with left:
        st.markdown('<div class="chart-card"><h3>资产结构变迁</h3>', unsafe_allow_html=True)
        render_asset_transition(b_view, grain)
        st.markdown("</div>", unsafe_allow_html=True)
    with right:
        st.markdown('<div class="chart-card"><h3>收益归因</h3>', unsafe_allow_html=True)
        render_clean_income_chart(d_view if not d_view.empty else d)
        st.markdown("</div>", unsafe_allow_html=True)

    st.markdown("### 明细表")
    table = f_view[
        ["date", "product_short", "tenor", "buy", "sell", "maturity", "buy_rate", "market_rate"]
    ].rename(
        columns={
            "date": "日期",
            "product_short": "产品",
            "tenor": "期限",
            "buy": "买入",
            "sell": "卖出",
            "maturity": "到期",
            "buy_rate": "买入利率",
            "market_rate": "市场利率",
        }
    )
    table["日期"] = table["日期"].dt.strftime("%y/%m/%d")
    st.dataframe(
        table.head(2000).style.format(
            {
                "买入": dynamic_number,
                "卖出": dynamic_number,
                "到期": dynamic_number,
                "买入利率": "{:.2f}",
                "市场利率": "{:.2f}",
            }
        ),
        hide_index=True,
        width="stretch",
    )


def render_product_tenor_flow(view: pd.DataFrame, grain: str) -> None:
    if view.empty:
        st.info("当前筛选条件下没有流量数据。")
        return
    data = view.copy()
    if grain == "按周":
        data["period"] = data["date"].dt.to_period("W").dt.start_time
    elif grain == "按月":
        data["period"] = data["date"].dt.to_period("M").dt.start_time
    else:
        data["period"] = data["date"]
    grouped = data.groupby(["period", "product_short", "tenor"], as_index=False)[["buy", "sell", "maturity"]].sum()
    long = grouped.melt(["period", "product_short", "tenor"], var_name="action", value_name="amount")
    long["action"] = long["action"].map({"buy": "买入", "sell": "卖出", "maturity": "到期"})
    long.loc[long["action"].isin(["卖出", "到期"]), "amount"] *= -1
    long["legend"] = long["product_short"] + " / " + long["tenor"] + " / " + long["action"]
    if alt is None:
        st.dataframe(long, hide_index=True)
        return
    chart = (
        alt.Chart(long)
        .mark_bar()
        .encode(
            x=alt.X("period:T", title=None, axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
            y=alt.Y("amount:Q", title="亿元"),
            color=alt.Color("action:N", scale=alt.Scale(domain=["买入", "卖出", "到期"], range=[JADE, RED, AMBER]), legend=alt.Legend(title=None)),
            column=alt.Column("product_short:N", title=None, header=alt.Header(labelOrient="top")),
            tooltip=[
                alt.Tooltip("period:T", title="日期", format="%Y-%m-%d"),
                "product_short:N",
                "tenor:N",
                "action:N",
                alt.Tooltip("amount:Q", title="金额", format=",.2f"),
            ],
        )
        .properties(height=300)
        .resolve_scale(y="shared")
    )
    st_altair(chart)


def render_asset_transition(view: pd.DataFrame, grain: str) -> None:
    if view.empty:
        st.info("当前筛选条件下没有资产结构数据。")
        return
    data = view.copy()
    if grain == "按周":
        data["period"] = data["date"].dt.to_period("W").dt.start_time
    elif grain == "按月":
        data["period"] = data["date"].dt.to_period("M").dt.start_time
    else:
        data["period"] = data["date"]
    grouped = data.groupby(["period", "product_short", "tenor"], as_index=False)[["balance", "rwa"]].sum()
    if alt is None:
        st.line_chart(grouped.pivot_table(index="period", columns="product_short", values="balance", aggfunc="sum"))
        return
    chart = (
        alt.Chart(grouped)
        .mark_area(opacity=0.72)
        .encode(
            x=alt.X("period:T", title=None, axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
            y=alt.Y("balance:Q", title="余额/亿元"),
            color=alt.Color("product_short:N", legend=alt.Legend(title=None, columns=2)),
            tooltip=[
                alt.Tooltip("period:T", title="日期", format="%Y-%m-%d"),
                "product_short:N",
                "tenor:N",
                alt.Tooltip("balance:Q", title="余额", format=",.2f"),
                alt.Tooltip("rwa:Q", title="RWA", format=",.2f"),
            ],
        )
        .properties(height=330)
    )
    st_altair(chart)


def render_future_console(daily: pd.DataFrame) -> None:
    st.markdown("## 控制台")
    tabs = st.tabs(["参数与跑批", "审计下载"])
    with tabs[0]:
        render_scenario_page(daily)
    with tabs[1]:
        render_audit_page()


@st.cache_data(show_spinner=False)
def load_scenario_rates_cached(db_text: str, file_mtime_ns: int) -> pd.DataFrame:
    return query_sqlite_cached(
        db_text,
        file_mtime_ns,
        """
        SELECT scenario_id, as_of_date, path_kind, rate_date, rate_type,
               tenor, rate_value, source_note
        FROM scenario_rate_paths
        ORDER BY scenario_id, path_kind, rate_date, rate_type, tenor
        """,
    )


@st.cache_data(show_spinner=False)
def load_actual_strategy_cached(db_text: str, file_mtime_ns: int) -> pd.DataFrame:
    return query_sqlite_cached(
        db_text,
        file_mtime_ns,
        """
        SELECT strategy_id, scenario_id, trade_date, trade_type, project_code,
               source, bill_type, face_value_cents, buy_rate,
               adjusted_maturity_date, is_key_sector, bill_weight, source_note
        FROM actual_strategy_trades
        ORDER BY trade_date
        LIMIT 200000
        """,
    )


def render_past_three_strategy(daily: pd.DataFrame) -> None:
    st.markdown("## 三策略对比")
    d = clean_daily_view(daily)
    rates = load_scenario_rates_cached(str(standard_db_path()), mtime_ns(standard_db_path()))
    actual = load_actual_strategy_cached(str(standard_db_path()), mtime_ns(standard_db_path()))
    actual_amount = 0.0
    if not actual.empty:
        actual_amount = float(actual["face_value_cents"].sum()) / 100.0 / YUAN_PER_YI
    st.markdown(
        '<div class="kpi-grid">'
        + metric_tile("事前最优策略", amount_yi(d.iloc[-1]["cum_total_return"] if not d.empty else 0.0), "基于当时未来假设")
        + metric_tile("事后最优策略", "待跑批", "基于后来实际情况的理论上限")
        + metric_tile("实际策略", amount_yi(actual_amount), "模拟逐笔流水，待真实流水替换")
        + metric_tile("情景利率路径", f"{len(rates):,} 行", "actual / forecast 双轨")
        + "</div>",
        unsafe_allow_html=True,
    )
    st.info("这里已经接入数据底座；事后最优策略需要用同一基准日资产底盘和实际路径另跑一次求解后展示。")


def render_past_assumption_actual() -> None:
    st.markdown("## 假设 vs 实际")
    rates = load_scenario_rates_cached(str(standard_db_path()), mtime_ns(standard_db_path()))
    actual = load_actual_strategy_cached(str(standard_db_path()), mtime_ns(standard_db_path()))
    if rates.empty:
        st.warning("未找到 scenario_rate_paths。")
        return
    rates["rate_date"] = pd.to_datetime(rates["rate_date"])
    rates["rate_percent"] = clean_numeric(rates["rate_value"]) * 100.0
    selected_type = st.selectbox("利率类型", sorted(rates["rate_type"].unique()))
    selected_tenors = st.multiselect("期限", sorted(rates[rates["rate_type"].eq(selected_type)]["tenor"].unique()), default=sorted(rates[rates["rate_type"].eq(selected_type)]["tenor"].unique())[:3])
    view = rates[(rates["rate_type"].eq(selected_type)) & (rates["tenor"].isin(selected_tenors))]
    if alt is not None:
        chart = (
            alt.Chart(view)
            .mark_line(strokeWidth=2)
            .encode(
                x=alt.X("rate_date:T", title=None, axis=alt.Axis(orient="top", format="%y/%m/%d", labelAngle=0)),
                y=alt.Y("rate_percent:Q", title="利率/%", scale=alt.Scale(zero=False)),
                color=alt.Color("path_kind:N", title=None, scale=alt.Scale(domain=["actual", "forecast"], range=[JADE, AMBER])),
                strokeDash=alt.StrokeDash("tenor:N", title="期限"),
                tooltip=[alt.Tooltip("rate_date:T", title="日期", format="%Y-%m-%d"), "path_kind:N", "tenor:N", alt.Tooltip("rate_percent:Q", title="利率", format=".2f")],
            )
            .properties(height=360)
        )
        st_altair(chart)
    else:
        st.dataframe(view.head(1000), hide_index=True)
    st.markdown("### 模拟实际策略流水预览")
    if actual.empty:
        st.info("未找到 actual_strategy_trades。")
    else:
        display = actual.head(500).copy()
        display["face_value_yi"] = clean_numeric(display["face_value_cents"]) / 100.0 / YUAN_PER_YI
        st.dataframe(
            display[["trade_date", "source", "bill_type", "face_value_yi", "buy_rate", "is_key_sector", "bill_weight"]].rename(
                columns={
                    "trade_date": "交易日",
                    "source": "来源",
                    "bill_type": "票据类型",
                    "face_value_yi": "票面/亿元",
                    "buy_rate": "买入利率",
                    "is_key_sector": "重点领域",
                    "bill_weight": "风险权重",
                }
            ),
            hide_index=True,
            width="stretch",
        )


def render_past_attribution() -> None:
    st.markdown("## 归因复盘")
    st.markdown(
        """
        <div class="note-card">
        后续复盘会把差异拆成四块：利率预测误差、被动直贴/被动转贴流入误差、
        执行偏差、约束变化。当前版本先展示假设与实际数据底座，待事后最优跑批后即可计算完整归因。
        </div>
        """,
        unsafe_allow_html=True,
    )


def sidebar() -> str:
    st.sidebar.markdown("### 票据司库")
    st.sidebar.caption("策略驾驶舱 · UI v6")
    module = st.sidebar.radio(
        "业务模块",
        ["站在现在看未来", "站在过去看现在"],
        key="ui_module",
    )
    if module == "站在现在看未来":
        page = st.sidebar.radio(
            "页面",
            ["总览", "详细展示", "控制台"],
            key="future_page",
        )
    else:
        page = st.sidebar.radio(
            "页面",
            ["三策略对比", "假设 vs 实际", "归因复盘"],
            key="past_page",
        )
    route = f"{module} / {page}"

    st.sidebar.divider()
    st.sidebar.markdown("#### 跑批任务")
    all_jobs = list_solver_jobs(APP_ROOT / "jobs")
    jobs = displayable_solver_jobs(all_jobs)
    if jobs:
        groups = list(dict.fromkeys(solver_job_group_key(job) for job in jobs))
        current_job = current_solver_job(jobs) or jobs[0]
        current_group = solver_job_group_key(current_job)
        group_index = groups.index(current_group) if current_group in groups else 0
        selected_group = st.sidebar.selectbox("情景分类", groups, index=group_index)
        group_jobs = [job for job in jobs if solver_job_group_key(job) == selected_group]
        labels = [solver_job_label(job) for job in group_jobs]
        current_dir = str(current_job.job_dir)
        current_index = next(
            (index for index, job in enumerate(group_jobs) if str(job.job_dir) == current_dir),
            0,
        )
        selected_label = st.sidebar.selectbox("结果版本", labels, index=current_index)
        selected_job = group_jobs[labels.index(selected_label)]
        st.session_state["selected_solver_job_dir"] = str(selected_job.job_dir)
        st.sidebar.caption(f"状态：`{selected_job.status}`")
        if selected_job.horizon_days:
            st.sidebar.caption(f"周期：`{selected_job.horizon_days}D`")
        st.sidebar.caption(f"情景：`{solver_job_group_key(selected_job)}`")
    else:
        st.sidebar.caption("暂无历史任务，使用默认结果。")

    st.sidebar.divider()
    st.sidebar.markdown("#### 数据源")
    st.sidebar.caption(f"报告目录：`{standard_report_dir()}`")
    st.sidebar.caption(f"SQLite：`{standard_db_path()}`")
    st.sidebar.divider()
    st.sidebar.markdown(
        '<div class="micro">页面只读取已固化结果；长耗时求解继续由后台 MindOpt job 执行。</div>',
        unsafe_allow_html=True,
    )
    return route


def main() -> None:
    st.set_page_config(page_title=APP_TITLE, page_icon="📊", layout="wide")
    inject_css()

    page = sidebar()
    daily = load_daily_summary()
    flow = load_flow_by_product_tenor()
    balance = load_balance_by_product_tenor()

    if page == "站在现在看未来 / 总览":
        render_future_overview(daily, flow, balance)
    elif page == "站在现在看未来 / 详细展示":
        render_future_detail(daily, flow, balance)
    elif page == "站在现在看未来 / 控制台":
        render_future_console(daily)
    elif page == "站在过去看现在 / 三策略对比":
        render_past_three_strategy(daily)
    elif page == "站在过去看现在 / 假设 vs 实际":
        render_past_assumption_actual()
    elif page == "站在过去看现在 / 归因复盘":
        render_past_attribution()
    else:
        render_manual_page()


if __name__ == "__main__":
    main()
