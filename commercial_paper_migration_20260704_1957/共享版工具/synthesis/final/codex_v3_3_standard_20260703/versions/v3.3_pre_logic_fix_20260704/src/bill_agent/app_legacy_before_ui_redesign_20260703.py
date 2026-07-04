"""Streamlit 五页入口。运行：streamlit run src/bill_agent/app.py"""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bill_agent.application import BillAgentService
from bill_agent.calendar import month_end_crossings
from bill_agent.china_holidays import DEFAULT_CHINA_CALENDAR
from bill_agent.config import (
    RuntimeConfig,
    build_constraint_schedule,
    load_runtime_config,
    save_runtime_config,
)
from bill_agent.db import BillDatabase
from bill_agent.domain import BillType, Source
from bill_agent.rates import RateRepository
from bill_agent.simulation import SimulationRunner
from bill_agent.ui_views import aggregate_asset_view, prepare_asset_snapshot
from bill_agent.validator import ReplayBill, ReplayTrade, ReplayValidator


YUAN_PER_YI = 100_000_000.0
TYPE_LABELS = {
    "silver": "银行承兑汇票",
    "commercial": "商业承兑汇票",
}
SOURCE_LABELS = {
    "direct": "直贴",
    "transfer": "转贴",
}
TRADE_LABELS = {
    "buy": "买入",
    "sell": "卖出",
}
ACTION_LABELS = {
    "passive_buy": "被动买入",
    "active_buy": "主动买入",
    "sell": "卖出",
}
ACTION_DETAIL = {
    "被动买入": "直贴流入与 12602 被动转贴买入，非 LP 主动决策，但占用规模和资金。",
    "主动买入": "LP 决策生成的 12601 转贴银行承兑汇票买入。",
    "卖出": "存量、当日被动流入、当日主动买入后的全口径卖出合计。",
}
DEFAULT_TENORS = ("1M", "3M", "6M")
DATE_DISPLAY_FORMAT = "%y/%m/%d"
MONTH_DISPLAY_FORMAT = "%y/%m"
DEFAULT_MONTH_END_BALANCE_TARGETS_YI = {
    date(2025, 1, 31): 3611.0,
    date(2025, 2, 28): 3583.0,
    date(2025, 3, 31): 3071.0,
    date(2025, 4, 30): 2802.0,
    date(2025, 5, 31): 2367.0,
    date(2025, 6, 30): 2244.0,
}


st.set_page_config(
    page_title="票据买卖智能体",
    page_icon="📈",
    layout="wide",
)

st.markdown(
    """
    <style>
    :root {
        --ink: #132238;
        --muted: #607086;
        --line: #d9e2ec;
        --paper: #f4f7fa;
        --panel: #ffffff;
        --buy: #147d92;
        --sell: #df6c32;
        --signal: #e7a72f;
    }
    html, body, [class*="css"] {
        font-family: "Microsoft YaHei UI", "PingFang SC", sans-serif;
        color: var(--ink);
    }
    .stApp {background: var(--paper);}
    .block-container {padding-top: 1.35rem; max-width: 1540px;}
    section[data-testid="stSidebar"] {
        background: #102238;
        border-right: 1px solid #263b53;
    }
    section[data-testid="stSidebar"] * {color: #eaf0f5;}
    section[data-testid="stSidebar"] div[role="radiogroup"] label {
        padding: .28rem .42rem;
        border-radius: .28rem;
    }
    h1, h2, h3 {
        color: var(--ink);
        letter-spacing: -.025em;
    }
    h1 {font-size: 2rem !important; font-weight: 760 !important;}
    h2 {font-size: 1.34rem !important; margin-top: 1.5rem !important;}
    div[data-testid="stMetric"] {
        background: var(--panel);
        border: 1px solid var(--line);
        border-top: 3px solid #91a4b8;
        padding: .8rem .9rem;
        border-radius: .35rem;
        box-shadow: 0 5px 18px rgba(18, 34, 56, .045);
    }
    div[data-testid="stMetric"] label {
        color: var(--muted);
        font-size: .78rem;
        letter-spacing: .04em;
    }
    div[data-testid="stMetricValue"] {
        font-family: "Bahnschrift", "DIN Alternate", "Microsoft YaHei UI", sans-serif;
        color: var(--ink);
        font-variant-numeric: tabular-nums;
    }
    .small-note {
        color: var(--muted);
        font-size: .92rem;
        line-height: 1.55;
    }
    .section-note {
        color: var(--muted);
        font-size: .95rem;
        margin-top: -.25rem;
        margin-bottom: .75rem;
    }
    .page-kicker {
        color: var(--buy);
        font-size: .72rem;
        font-weight: 750;
        letter-spacing: .14em;
        margin-bottom: .18rem;
        text-transform: uppercase;
    }
    .page-thesis {
        background: var(--panel);
        border-left: 5px solid var(--signal);
        border-bottom: 1px solid var(--line);
        padding: .95rem 1.1rem;
        margin: .25rem 0 1.1rem 0;
        color: #43536a;
        line-height: 1.65;
    }
    .chart-caption {
        color: var(--muted);
        font-size: .82rem;
        border-top: 1px solid var(--line);
        padding-top: .48rem;
        margin-top: -.35rem;
    }
    div[data-testid="stDataFrame"] {
        border: 1px solid var(--line);
        background: var(--panel);
    }
    .stButton > button[kind="primary"] {
        background: var(--ink);
        border-color: var(--ink);
        border-radius: .3rem;
    }
    .standard-answer-band {
        background: #edf4f7;
        border: 1px solid #bfd0d8;
        border-left: 6px solid var(--buy);
        padding: 1rem 1.2rem;
        margin: .5rem 0 1rem;
    }
    .standard-answer-tag {
        color: var(--buy);
        font-size: .72rem;
        font-weight: 800;
        letter-spacing: .12em;
        text-transform: uppercase;
    }
    .standard-answer-title {
        color: var(--ink);
        font-size: 1.2rem;
        font-weight: 760;
        margin: .22rem 0 .3rem;
    }
    .standard-answer-meta {
        color: var(--muted);
        font-size: .84rem;
        line-height: 1.55;
    }
    @media (max-width: 900px) {
        .block-container {padding-left: 1rem; padding-right: 1rem;}
        h1 {font-size: 1.65rem !important;}
    }
    </style>
    """,
    unsafe_allow_html=True,
)


page = st.sidebar.radio(
    "功能导航",
    [
        "经营总览",
        "场景配置与跑批",
        "市场与自然现金流",
        "资产底盘",
        "未来最优策略",
        "约束与应急",
        "收益与归因",
        "执行与审计",
    ],
)
database_path = Path(
    st.sidebar.text_input(
        "SQLite 数据库路径",
        os.getenv("BILL_AGENT_DB", "output/bill_agent.sqlite"),
    )
)
st.sidebar.caption("发布包不携带大体积 SQLite；请指向导入后或 smoke 数据库。")
st.sidebar.divider()
st.sidebar.caption("金额：亿元｜收益：万元｜利率：%")


def db_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


@st.cache_data(show_spinner=False)
def query_cached(
    db_path: str,
    db_mtime: int,
    sql: str,
    params: tuple[object, ...] = (),
) -> pd.DataFrame:
    del db_mtime  # cache key only; SQLite opens by path below.
    path = Path(db_path)
    if not path.exists():
        return pd.DataFrame()
    connection = sqlite3.connect(path)
    try:
        return pd.read_sql_query(sql, connection, params=params)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return pd.DataFrame()
        raise
    finally:
        connection.close()


def query(sql: str, params: tuple[object, ...] = ()) -> pd.DataFrame:
    return query_cached(
        str(database_path.resolve()),
        db_mtime_ns(database_path),
        sql,
        params,
    )


def month_ends_between(start: date, end: date) -> list[date]:
    current = date(start.year, start.month, 1)
    output: list[date] = []
    while current <= end:
        next_month = (
            date(current.year + 1, 1, 1)
            if current.month == 12
            else date(current.year, current.month + 1, 1)
        )
        last = next_month - timedelta(days=1)
        if start <= last <= end:
            output.append(last)
        current = next_month
    return output


def load_config() -> RuntimeConfig:
    database = BillDatabase(database_path)
    try:
        return load_runtime_config(database)
    except (OSError, sqlite3.Error, ValueError):
        return RuntimeConfig()


def save_config(config: RuntimeConfig) -> None:
    save_runtime_config(BillDatabase(database_path), config)


def zh_amount(value: float) -> str:
    return f"{value / YUAN_PER_YI:,.2f}"


def display_date(value: date | pd.Timestamp | str) -> str:
    return pd.to_datetime(value).strftime(DATE_DISPLAY_FORMAT)


def display_month(value: date | pd.Timestamp | str) -> str:
    return pd.to_datetime(value).strftime(MONTH_DISPLAY_FORMAT)


def standard_report_dir() -> Path:
    shared = Path(__file__).resolve().parents[3] / "Codex共享区"
    latest = shared / "standard_answer_180d_20260703"
    return latest if latest.exists() else shared / "reports" / "standard_answer_180d"


@st.cache_data(show_spinner=False)
def read_csv_cached(path_text: str, mtime: int) -> pd.DataFrame:
    del mtime
    path = Path(path_text)
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


def load_standard_daily_path() -> pd.DataFrame:
    path = standard_report_dir() / "180天满血标准答案_每日汇总.csv"
    return read_csv_cached(str(path), db_mtime_ns(path))


def render_page_intro(kicker: str, thesis: str) -> None:
    st.markdown(
        f'<div class="page-kicker">{kicker}</div>'
        f'<div class="page-thesis">{thesis}</div>',
        unsafe_allow_html=True,
    )


def label_types(frame: pd.DataFrame) -> pd.DataFrame:
    if "bill_type" in frame:
        frame["票据类型"] = frame["bill_type"].map(TYPE_LABELS).fillna(
            frame["bill_type"]
        )
    if "source" in frame:
        frame["来源"] = frame["source"].map(SOURCE_LABELS).fillna(
            frame["source"]
        )
    if "trade_type" in frame:
        frame["交易类型"] = frame["trade_type"].map(TRADE_LABELS).fillna(
            frame["trade_type"]
        )
    return frame


def pct_to_bp(value: float) -> float:
    return value * 10_000.0


def pct_to_percent(value: float) -> float:
    return value * 100.0


def on_balance_rwa_ratio(source: str, bill_type: str) -> float:
    if source == "direct" and bill_type == "commercial":
        return 1.0
    return 0.4


def load_transfer_rates() -> pd.DataFrame:
    rates = query(
        """
        SELECT rate_date, tenor, rate_value, is_forecast
        FROM rates
        WHERE rate_type='TRANSFER'
        ORDER BY rate_date, tenor
        """
    )
    if rates.empty:
        return rates
    rates["rate_date"] = pd.to_datetime(rates["rate_date"])
    rates["利率（bp）"] = rates["rate_value"].map(pct_to_bp)
    rates["利率（%）"] = rates["rate_value"].map(pct_to_percent)
    rates["数据类型"] = rates["is_forecast"].map({0: "实际", 1: "预测"})
    return rates


def load_trades() -> pd.DataFrame:
    trades = query(
        """
        SELECT t.decision_date, t.bill_id, t.trade_type,
               t.amount_cents/100.0 AS amount,
               t.market_rate, COALESCE(t.realized_pnl_cents,0)/100.0 AS realized_pnl,
               t.score, b.source, b.bill_type, b.project_code
        FROM trades t
        JOIN bills b ON b.id=t.bill_id
        ORDER BY t.decision_date, t.id
        """
    )
    if trades.empty:
        return trades
    trades = label_types(trades)
    trades["decision_date"] = pd.to_datetime(trades["decision_date"])
    trades["金额（亿元）"] = trades["amount"] / YUAN_PER_YI
    trades["市场利率（bp）"] = trades["market_rate"].map(pct_to_bp)
    trades["市场利率（%）"] = trades["market_rate"].map(pct_to_percent)
    return trades


def load_strategy_operations() -> pd.DataFrame:
    """全口径日操作。优先用 simulation_daily；没有跑批日表时退回 trades。"""

    daily = query(
        """
        SELECT simulation_date,
               passive_buy_cents/100.0 AS passive_buy,
               active_buy_cents/100.0 AS active_buy,
               sell_cents/100.0 AS sell,
               solver_success,
               solver_message
        FROM simulation_daily
        ORDER BY simulation_date
        """
    )
    if not daily.empty:
        daily["日期"] = pd.to_datetime(daily["simulation_date"])
        rows: list[dict[str, object]] = []
        for _, row in daily.iterrows():
            for key in ("passive_buy", "active_buy", "sell"):
                amount = float(row[key])
                if amount == 0:
                    continue
                action = ACTION_LABELS[key]
                rows.append(
                    {
                        "日期": row["日期"],
                        "操作类型": action,
                        "金额（亿元）": (
                            -amount if key == "sell" else amount
                        )
                        / YUAN_PER_YI,
                        "绝对金额（亿元）": amount / YUAN_PER_YI,
                        "求解状态": (
                            "成功" if int(row["solver_success"]) else "失败"
                        ),
                        "说明": row["solver_message"],
                    }
                )
        return pd.DataFrame(
            rows,
            columns=[
                "日期",
                "操作类型",
                "金额（亿元）",
                "绝对金额（亿元）",
                "求解状态",
                "说明",
            ],
        )

    trades = load_trades()
    if trades.empty:
        return pd.DataFrame(
            columns=["日期", "操作类型", "金额（亿元）", "绝对金额（亿元）"]
        )
    frame = trades.copy()
    frame["日期"] = frame["decision_date"]
    frame["操作类型"] = frame["trade_type"].map(
        {"buy": "主动买入", "sell": "卖出"}
    )
    frame["金额（亿元）"] = frame.apply(
        lambda row: (
            -float(row["amount"])
            if row["trade_type"] == "sell"
            else float(row["amount"])
        )
        / YUAN_PER_YI,
        axis=1,
    )
    frame["绝对金额（亿元）"] = frame["amount"] / YUAN_PER_YI
    return frame[["日期", "操作类型", "金额（亿元）", "绝对金额（亿元）"]]


def load_operation_details() -> pd.DataFrame:
    """按期限、类型和来源拆分滚动执行操作。"""

    empty = pd.DataFrame(
        columns=[
            "日期",
            "操作类型",
            "金额（亿元）",
            "绝对金额（亿元）",
            "实际结清期限",
            "票据类型",
            "来源",
            "科目编码",
        ]
    )
    bounds = query(
        """
        SELECT MIN(simulation_date) AS start_date,
               MAX(simulation_date) AS end_date
        FROM simulation_daily
        """
    )
    if (
        bounds.empty
        or pd.isna(bounds.iloc[0]["start_date"])
        or pd.isna(bounds.iloc[0]["end_date"])
    ):
        return empty
    start_date = str(bounds.iloc[0]["start_date"])
    end_date = str(bounds.iloc[0]["end_date"])
    buys = query(
        """
        SELECT buy_date AS action_date, 'buy' AS trade_type,
               face_value_cents/100.0 AS amount, source, bill_type,
               project_code, adjusted_maturity_date
        FROM bills
        WHERE buy_date BETWEEN ? AND ?
        """,
        (start_date, end_date),
    )
    sells = query(
        """
        SELECT t.decision_date AS action_date, 'sell' AS trade_type,
               t.amount_cents/100.0 AS amount, b.source, b.bill_type,
               b.project_code, b.adjusted_maturity_date
        FROM trades t
        JOIN bills b ON b.id=t.bill_id
        WHERE t.trade_type='sell'
          AND t.decision_date BETWEEN ? AND ?
        """,
        (start_date, end_date),
    )
    frame = pd.concat([buys, sells], ignore_index=True)
    if frame.empty:
        return empty
    frame["日期"] = pd.to_datetime(frame["action_date"])
    frame["adjusted_maturity_date"] = pd.to_datetime(
        frame["adjusted_maturity_date"]
    )
    frame["操作类型"] = frame.apply(
        lambda row: (
            "卖出"
            if row["trade_type"] == "sell"
            else (
                "主动买入"
                if int(row["project_code"]) == 12601
                else "被动买入"
            )
        ),
        axis=1,
    )
    frame["实际结清期限"] = frame.apply(
        lambda row: (
            "ON"
            if month_end_crossings(
                row["日期"].date(),
                row["adjusted_maturity_date"].date(),
            )
            == 0
            else (
                f"{min(month_end_crossings(row['日期'].date(), row['adjusted_maturity_date'].date()), 6)}M"
            )
        ),
        axis=1,
    )
    frame = label_types(frame)
    frame["科目编码"] = frame["project_code"].astype(int).astype(str)
    frame["绝对金额（亿元）"] = frame["amount"] / YUAN_PER_YI
    frame["金额（亿元）"] = frame.apply(
        lambda row: (
            -row["绝对金额（亿元）"]
            if row["trade_type"] == "sell"
            else row["绝对金额（亿元）"]
        ),
        axis=1,
    )
    return frame[
        [
            "日期",
            "操作类型",
            "金额（亿元）",
            "绝对金额（亿元）",
            "实际结清期限",
            "票据类型",
            "来源",
            "科目编码",
        ]
    ]


def load_planned_operations() -> pd.DataFrame:
    """读取单个决策日看到的未来预案买卖。"""

    frame = query(
        """
        SELECT decision_date, plan_date, operation_type, item_key,
               amount_cents/100.0 AS amount
        FROM planned_operations
        WHERE operation_type IN ('buy','sell')
        ORDER BY decision_date, plan_date, operation_type, item_key
        """
    )
    empty = pd.DataFrame(
        columns=[
            "决策日",
            "日期",
            "操作类型",
            "金额（亿元）",
            "绝对金额（亿元）",
            "实际结清期限",
            "票据类型",
            "来源",
            "科目编码",
        ]
    )
    if frame.empty:
        return empty
    output = pd.DataFrame(index=frame.index)
    output["决策日"] = frame["decision_date"].astype(str)
    output["日期"] = pd.to_datetime(frame["plan_date"])
    output["绝对金额（亿元）"] = frame["amount"].astype(float) / YUAN_PER_YI
    buy_mask = frame["operation_type"].eq("buy")
    sell_mask = ~buy_mask
    output["操作类型"] = np.where(buy_mask, "主动买入", "卖出")
    output["金额（亿元）"] = np.where(
        buy_mask,
        output["绝对金额（亿元）"],
        -output["绝对金额（亿元）"],
    )
    output["实际结清期限"] = ""
    output["票据类型"] = TYPE_LABELS["silver"]
    output["来源"] = SOURCE_LABELS["transfer"]
    output["科目编码"] = np.where(buy_mask, "12601", "")

    buy_parts = frame.loc[buy_mask, "item_key"].str.split("|", expand=True)
    if not buy_parts.empty and 2 in buy_parts:
        output.loc[buy_mask, "实际结清期限"] = buy_parts[2].fillna("")

    sell_parts = frame.loc[sell_mask, "item_key"].str.split("|", expand=True)
    if not sell_parts.empty:
        output.loc[sell_mask, "来源"] = sell_parts[0].map(SOURCE_LABELS).fillna(
            sell_parts[0]
        )
        output.loc[sell_mask, "票据类型"] = sell_parts[1].map(TYPE_LABELS).fillna(
            sell_parts[1]
        )
        maturity = pd.to_datetime(sell_parts[3], errors="coerce")
        plan_dates = output.loc[sell_mask, "日期"]
        maturity = maturity.fillna(plan_dates)
        crossings = (
            (maturity.dt.year - plan_dates.dt.year) * 12
            + maturity.dt.month
            - plan_dates.dt.month
        ).clip(lower=0, upper=6)
        output.loc[sell_mask, "实际结清期限"] = np.where(
            crossings.eq(0),
            "ON",
            crossings.astype(int).astype(str) + "M",
        )
    return output[empty.columns]


def load_standard_answer() -> pd.DataFrame:
    return query(
        """
        SELECT decision_date, evaluation_end, solver, solver_status,
               objective,
               total_buy_cents/100.0 AS total_buy,
               total_sell_cents/100.0 AS total_sell,
               terminal_cash_cents/100.0 AS terminal_cash,
               group_count, buy_family_count, variable_count,
               equality_count, inequality_count, nonzero_count,
               solve_seconds, total_seconds, created_at
        FROM standard_answer_runs
        ORDER BY created_at DESC
        LIMIT 1
        """
    )


def load_planned_holdings() -> pd.DataFrame:
    """读取单个决策日看到的未来持仓规模路径，并在后端压缩到展示粒度。"""

    frame = query(
        """
        WITH raw AS (
            SELECT decision_date, plan_date, item_key,
                   amount_cents/100.0 AS amount,
                   instr(item_key, '|') AS p1
            FROM planned_operations
            WHERE operation_type='holding'
        ),
        part1 AS (
            SELECT decision_date, plan_date, amount,
                   substr(item_key, 1, p1 - 1) AS source_raw,
                   substr(item_key, p1 + 1) AS rest1
            FROM raw
        ),
        part2 AS (
            SELECT decision_date, plan_date, amount, source_raw,
                   substr(rest1, 1, instr(rest1, '|') - 1) AS bill_type_raw,
                   substr(rest1, instr(rest1, '|') + 1) AS rest2
            FROM part1
        ),
        part3 AS (
            SELECT decision_date, plan_date, amount, source_raw, bill_type_raw,
                   substr(rest2, 1, instr(rest2, '|') - 1) AS buy_rate_raw,
                   substr(rest2, instr(rest2, '|') + 1) AS rest3
            FROM part2
        ),
        parsed AS (
            SELECT decision_date, plan_date, source_raw, bill_type_raw,
                   buy_rate_raw,
                   substr(rest3, 1, instr(rest3, '|') - 1) AS maturity,
                   SUM(amount) AS amount
            FROM part3
            GROUP BY 1,2,3,4,5,6
        )
        SELECT * FROM parsed
        ORDER BY decision_date, plan_date, source_raw, bill_type_raw, maturity
        """
    )
    empty = pd.DataFrame(
        columns=[
            "决策日",
            "日期",
            "持仓余额（亿元）",
            "实际结清期限",
            "票据类型",
            "来源",
            "产品结构",
            "买入利率（%）",
        ]
    )
    if frame.empty:
        return empty
    output = frame.copy()
    output["maturity"] = pd.to_datetime(output["maturity"], errors="coerce")
    output["日期"] = pd.to_datetime(output["plan_date"])
    month_gap = (
        (output["maturity"].dt.year - output["日期"].dt.year) * 12
        + output["maturity"].dt.month
        - output["日期"].dt.month
    ).fillna(0)
    output["实际结清期限"] = month_gap.map(
        lambda value: "ON" if value <= 0 else f"{min(int(value), 6)}M"
    )
    output["来源"] = output["source_raw"].map(SOURCE_LABELS).fillna(
        output["source_raw"]
    )
    output["票据类型"] = output["bill_type_raw"].map(TYPE_LABELS).fillna(
        output["bill_type_raw"]
    )
    output["产品结构"] = output["来源"] + "·" + output["票据类型"]
    output["持仓余额（亿元）"] = output["amount"] / YUAN_PER_YI
    output["buy_rate_raw"] = pd.to_numeric(
        output["buy_rate_raw"],
        errors="coerce",
    ).fillna(0.0)
    output["利率加权余额"] = output["持仓余额（亿元）"] * output["buy_rate_raw"] * 100
    grouped = (
        output.groupby(
            ["decision_date", "日期", "来源", "票据类型", "产品结构", "实际结清期限"],
            as_index=False,
        )
        .agg(
            **{
                "持仓余额（亿元）": ("持仓余额（亿元）", "sum"),
                "利率加权余额": ("利率加权余额", "sum"),
            }
        )
        .rename(columns={"decision_date": "决策日"})
    )
    grouped["买入利率（%）"] = grouped["利率加权余额"] / grouped[
        "持仓余额（亿元）"
    ]
    return grouped[
        [
            "决策日",
            "日期",
            "持仓余额（亿元）",
            "实际结清期限",
            "票据类型",
            "来源",
            "产品结构",
            "买入利率（%）",
        ]
    ]


def load_future_maturity_schedule() -> pd.DataFrame:
    """按实际结清日列出未来自然到期。"""

    frame = query(
        """
        SELECT adjusted_maturity_date, source, bill_type,
               SUM(face_value_cents)/100.0 AS amount
        FROM bills
        GROUP BY 1,2,3
        ORDER BY 1,2,3
        """
    )
    empty = pd.DataFrame(
        columns=[
            "日期",
            "到期月份",
            "来源",
            "票据类型",
            "产品结构",
            "到期金额（亿元）",
        ]
    )
    if frame.empty:
        return empty
    frame = label_types(frame)
    frame["日期"] = pd.to_datetime(frame["adjusted_maturity_date"])
    frame["到期月份"] = frame["日期"].dt.strftime(MONTH_DISPLAY_FORMAT)
    frame["产品结构"] = frame["来源"] + "·" + frame["票据类型"]
    frame["到期金额（亿元）"] = frame["amount"] / YUAN_PER_YI
    return frame[
        [
            "日期",
            "到期月份",
            "来源",
            "票据类型",
            "产品结构",
            "到期金额（亿元）",
        ]
    ]


def load_constraint_margins() -> pd.DataFrame:
    frame = query(
        """
        SELECT decision_date, constraint_date, constraint_name, item_key,
               margin_cents/10000000000.0 AS margin_yi,
               shadow_price
        FROM planned_constraint_margins
        ORDER BY decision_date, constraint_date, constraint_name, item_key
        """
    )
    if frame.empty:
        return pd.DataFrame(
            columns=["决策日", "约束日期", "约束", "分组", "余量（亿元）", "影子价格", "状态"]
        )
    frame["余量（亿元）"] = frame["margin_yi"].astype(float)
    frame["状态"] = frame["余量（亿元）"].map(
        lambda value: "绑定/紧约束" if abs(value) < 0.0001 else "有余量"
    )
    return frame.rename(
        columns={
            "decision_date": "决策日",
            "constraint_date": "约束日期",
            "constraint_name": "约束",
            "item_key": "分组",
            "shadow_price": "影子价格",
        }
    )[["决策日", "约束日期", "约束", "分组", "余量（亿元）", "影子价格", "状态"]]


def compare_plan_consistency(
    base_decision: str,
    rerun_decision: str,
) -> pd.DataFrame:
    """比较T+0预案尾部与T+k重算预案。"""

    frame = query(
        """
        SELECT decision_date, plan_date, operation_type, item_key,
               amount_cents/100.0 AS amount
        FROM planned_operations
        WHERE decision_date IN (?,?)
          AND plan_date >= ?
          AND operation_type IN ('buy','sell')
        """,
        (base_decision, rerun_decision, rerun_decision),
    )
    if frame.empty:
        return pd.DataFrame(
            columns=[
                "日期",
                "操作类型",
                "分组",
                "T+0预案金额（亿元）",
                "T+k重算金额（亿元）",
                "差异（亿元）",
                "状态",
            ]
        )
    pivot = (
        frame.pivot_table(
            index=["plan_date", "operation_type", "item_key"],
            columns="decision_date",
            values="amount",
            aggfunc="sum",
            fill_value=0.0,
        )
        .reset_index()
        .rename_axis(None, axis=1)
    )
    for column in (base_decision, rerun_decision):
        if column not in pivot:
            pivot[column] = 0.0
    pivot["差异（亿元）"] = (
        (pivot[rerun_decision] - pivot[base_decision]) / YUAN_PER_YI
    )
    pivot["状态"] = pivot["差异（亿元）"].map(
        lambda value: "一致" if abs(value) < 0.0001 else "不一致"
    )
    pivot["操作类型"] = pivot["operation_type"].map(
        {"buy": "主动买入", "sell": "卖出"}
    )
    return pivot.rename(
        columns={
            "plan_date": "日期",
            "item_key": "分组",
            base_decision: "T+0预案金额（亿元）",
            rerun_decision: "T+k重算金额（亿元）",
        }
    ).assign(
        **{
            "T+0预案金额（亿元）": lambda df: df["T+0预案金额（亿元）"]
            / YUAN_PER_YI,
            "T+k重算金额（亿元）": lambda df: df["T+k重算金额（亿元）"]
            / YUAN_PER_YI,
        }
    )[
        [
            "日期",
            "操作类型",
            "分组",
            "T+0预案金额（亿元）",
            "T+k重算金额（亿元）",
            "差异（亿元）",
            "状态",
        ]
    ]


def render_strategy_chart(
    rates: pd.DataFrame,
    operations: pd.DataFrame,
    *,
    start: date,
    end: date,
    tenors: list[str],
    actions: list[str],
    color_dimension: str = "操作类型",
) -> None:
    if rates.empty:
        rate_frame = pd.DataFrame(
            columns=["日期", "tenor", "利率（%）", "数据类型"]
        )
    else:
        rate_frame = rates[
            (rates["rate_date"].dt.date >= start)
            & (rates["rate_date"].dt.date <= end)
            & (rates["tenor"].isin(tenors))
        ].copy()
        rate_frame["日期"] = rate_frame["rate_date"].dt.strftime("%Y-%m-%d")
    if operations.empty:
        op_frame = pd.DataFrame(
            columns=["日期", "操作类型", "金额（亿元）", "绝对金额（亿元）"]
        )
    else:
        op_frame = operations[
            (operations["日期"].dt.date >= start)
            & (operations["日期"].dt.date <= end)
            & (operations["操作类型"].isin(actions))
        ].copy()
        op_frame["日期"] = op_frame["日期"].dt.strftime("%Y-%m-%d")
        op_frame["产品结构"] = (
            op_frame.get("来源", pd.Series(index=op_frame.index, dtype=str))
            .fillna("未拆分")
            .astype(str)
            + "·"
            + op_frame.get(
                "票据类型",
                pd.Series(index=op_frame.index, dtype=str),
            )
            .fillna("未拆分")
            .astype(str)
        )
        op_frame.loc[
            op_frame["产品结构"] == "未拆分·未拆分",
            "产品结构",
        ] = "未拆分"
        if "实际结清期限" not in op_frame:
            op_frame["实际结清期限"] = "未拆分"
        product_frame = (
            op_frame.groupby(
                ["日期", "操作类型", "产品结构"],
                as_index=False,
            )["金额（亿元）"]
            .sum()
        )
        tenor_frame = (
            op_frame.groupby(
                ["日期", "操作类型", "实际结清期限"],
                as_index=False,
            )["金额（亿元）"]
            .sum()
        )
    if op_frame.empty:
        product_frame = pd.DataFrame(
            columns=["日期", "操作类型", "产品结构", "金额（亿元）"]
        )
        tenor_frame = pd.DataFrame(
            columns=["日期", "操作类型", "实际结清期限", "金额（亿元）"]
        )
    if rate_frame.empty and op_frame.empty:
        st.warning("所选区间没有利率或操作数据。")
        return
    if op_frame.empty:
        st.info("所选区间没有买卖操作，仍展示利率走势。")
    if rate_frame.empty:
        st.info("所选区间没有转贴利率数据，仍展示买卖操作。")

    chart_spec = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "datasets": {
            "rates": rate_frame[
                ["日期", "tenor", "利率（%）", "数据类型"]
            ].to_dict("records"),
            "product_operations": product_frame.to_dict("records"),
            "tenor_operations": tenor_frame.to_dict("records"),
        },
        "vconcat": [
            {
                "title": {
                    "text": "市场利率路径",
                    "anchor": "start",
                    "color": "#22364e",
                    "fontSize": 14,
                },
                "height": 185,
                "data": {"name": "rates"},
                "mark": {
                    "type": "line",
                    "point": False,
                    "strokeWidth": 2.2,
                },
                "encoding": {
                    "x": {
                        "field": "日期",
                        "type": "temporal",
                        "title": None,
                        "axis": {"format": "%y/%m/%d"},
                    },
                    "y": {
                        "field": "利率（%）",
                        "type": "quantitative",
                        "title": "市场利率（%）",
                        "scale": {"zero": False},
                    },
                    "color": {
                        "field": "tenor",
                        "title": "利率期限",
                        "scale": {
                            "domain": ["1M", "3M", "6M"],
                            "range": ["#147d92", "#496a93", "#856a9d"],
                        },
                    },
                    "strokeDash": {
                        "field": "数据类型",
                        "title": "实际/预测",
                    },
                    "tooltip": [
                        {
                            "field": "日期",
                            "type": "temporal",
                            "title": "日期",
                            "format": "%y/%m/%d",
                        },
                        {"field": "tenor", "title": "期限"},
                        {
                            "field": "利率（%）",
                            "type": "quantitative",
                            "title": "利率（%）",
                            "format": ".2f",
                        },
                        {"field": "数据类型", "title": "数据类型"},
                    ],
                },
            },
            {
                "title": {
                    "text": "每日买卖 · 产品结构",
                    "subtitle": "买入向上，卖出向下",
                    "anchor": "start",
                    "color": "#22364e",
                    "fontSize": 14,
                },
                "height": 205,
                "layer": [
                    {
                        "mark": {
                            "type": "rule",
                            "color": "#132238",
                            "strokeWidth": 2.4,
                        },
                        "encoding": {"y": {"datum": 0}},
                    },
                    {
                        "data": {"name": "product_operations"},
                        "mark": {"type": "bar", "tooltip": True},
                        "encoding": {
                            "x": {
                                "field": "日期",
                                "type": "temporal",
                                "title": None,
                                "axis": {"format": "%y/%m/%d"},
                            },
                            "y": {
                                "field": "金额（亿元）",
                                "type": "quantitative",
                                "title": "金额（亿元）",
                            },
                            "color": {
                                "field": "产品结构",
                                "title": "产品",
                                "scale": {
                                    "domain": [
                                        "直贴·银行承兑汇票",
                                        "转贴·银行承兑汇票",
                                        "直贴·商业承兑汇票",
                                        "转贴·商业承兑汇票",
                                        "未拆分",
                                    ],
                                    "range": [
                                        "#147d92",
                                        "#496a93",
                                        "#e7a72f",
                                        "#df6c32",
                                        "#91a1b2",
                                    ],
                                },
                            },
                            "order": {
                                "field": "产品结构",
                                "sort": "ascending",
                            },
                            "tooltip": [
                                {
                                    "field": "日期",
                                    "type": "temporal",
                                    "title": "日期",
                                    "format": "%y/%m/%d",
                                },
                                {
                                    "field": "操作类型",
                                    "title": "操作类型",
                                },
                                {"field": "产品结构", "title": "产品"},
                                {
                                    "field": "金额（亿元）",
                                    "type": "quantitative",
                                    "title": "带方向金额（亿元）",
                                    "format": ",.2f",
                                },
                            ],
                        },
                    },
                ],
            },
            {
                "title": {
                    "text": "每日买卖 · 实际结清期限",
                    "subtitle": "期限按实际结清月份归属",
                    "anchor": "start",
                    "color": "#22364e",
                    "fontSize": 14,
                },
                "height": 205,
                "layer": [
                    {
                        "mark": {
                            "type": "rule",
                            "color": "#132238",
                            "strokeWidth": 2.4,
                        },
                        "encoding": {"y": {"datum": 0}},
                    },
                    {
                        "data": {"name": "tenor_operations"},
                        "mark": {"type": "bar", "tooltip": True},
                        "encoding": {
                            "x": {
                                "field": "日期",
                                "type": "temporal",
                                "title": "决策日期",
                                "axis": {"format": "%y/%m/%d"},
                            },
                            "y": {
                                "field": "金额（亿元）",
                                "type": "quantitative",
                                "title": "金额（亿元）",
                            },
                            "color": {
                                "field": "实际结清期限",
                                "title": "期限",
                                "scale": {
                                    "domain": [
                                        "ON",
                                        "1M",
                                        "2M",
                                        "3M",
                                        "4M",
                                        "5M",
                                        "6M",
                                        "未拆分",
                                    ],
                                    "range": [
                                        "#b7c8d6",
                                        "#6ba7b5",
                                        "#147d92",
                                        "#496a93",
                                        "#856a9d",
                                        "#bd7c66",
                                        "#df6c32",
                                        "#91a1b2",
                                    ],
                                },
                            },
                            "order": {
                                "field": "实际结清期限",
                                "sort": "ascending",
                            },
                            "tooltip": [
                                {
                                    "field": "日期",
                                    "type": "temporal",
                                    "title": "日期",
                                    "format": "%y/%m/%d",
                                },
                                {
                                    "field": "操作类型",
                                    "title": "操作类型",
                                },
                                {
                                    "field": "实际结清期限",
                                    "title": "实际结清期限",
                                },
                                {
                                    "field": "金额（亿元）",
                                    "type": "quantitative",
                                    "title": "带方向金额（亿元）",
                                    "format": ",.2f",
                                },
                            ],
                        },
                    },
                ],
            },
        ],
        "resolve": {"scale": {"color": "independent", "x": "shared"}},
        "config": {
            "background": "#ffffff",
            "view": {"stroke": None},
            "concat": {"spacing": 26},
            "axis": {
                "gridColor": "#e8edf2",
                "domainColor": "#9aabba",
                "labelColor": "#4f6074",
                "titleColor": "#22364e",
            },
            "legend": {
                "orient": "bottom",
                "direction": "horizontal",
                "labelColor": "#4f6074",
                "titleColor": "#22364e",
            },
        },
    }
    st.vega_lite_chart(spec=chart_spec, use_container_width=True)


def parse_actual_scale_file(
    uploaded_file,
    unit_multiplier: float,
) -> list[tuple[date, int, float, float, float, str]]:
    """读取实际科目余额模板并转换为数据库行。"""

    if uploaded_file.name.lower().endswith(".csv"):
        frame = pd.read_csv(uploaded_file)
    else:
        frame = pd.read_excel(uploaded_file)
    frame.columns = [str(column).strip() for column in frame.columns]
    aliases = {
        "日期": ["日期", "balance_date"],
        "科目编码": ["科目编码", "project_code"],
        "借方发生额": ["借方发生额", "debit_amount"],
        "贷方发生额": ["贷方发生额", "credit_amount"],
        "日终余额": ["日终余额", "closing_balance"],
    }
    rename: dict[str, str] = {}
    for target, candidates in aliases.items():
        source = next(
            (candidate for candidate in candidates if candidate in frame.columns),
            None,
        )
        if source is None:
            raise ValueError(f"缺少必填列：{target}")
        rename[source] = target
    frame = frame.rename(columns=rename)
    frame["日期"] = pd.to_datetime(frame["日期"], errors="raise").dt.date
    for column in ("科目编码", "借方发生额", "贷方发生额", "日终余额"):
        frame[column] = pd.to_numeric(frame[column], errors="raise")
    valid_codes = {12501, 12502, 12505, 12506, 12601, 12602}
    invalid_codes = sorted(set(frame["科目编码"].astype(int)) - valid_codes)
    if invalid_codes:
        raise ValueError(f"存在无效科目编码：{invalid_codes}")
    if (frame[["借方发生额", "贷方发生额", "日终余额"]] < 0).any().any():
        raise ValueError("借方发生额、贷方发生额和日终余额不得为负")
    return [
        (
            row["日期"],
            int(row["科目编码"]),
            float(row["日终余额"]) * unit_multiplier,
            float(row["借方发生额"]) * unit_multiplier,
            float(row["贷方发生额"]) * unit_multiplier,
            uploaded_file.name,
        )
        for _, row in frame.iterrows()
    ]


def load_actual_strategy_comparison() -> pd.DataFrame:
    """按日期和银/商票比较实际会计规模与策略账本。"""

    actual = query(
        """
        SELECT balance_date AS date,
               CASE WHEN project_code IN (12501,12505,12601)
                    THEN '银行承兑汇票' ELSE '商业承兑汇票' END AS bill_type,
               SUM(closing_balance_cents)/10000000000.0 AS actual_balance,
               SUM(debit_amount_cents)/10000000000.0 AS actual_debit,
               SUM(credit_amount_cents)/10000000000.0 AS actual_credit
        FROM actual_daily_balances
        GROUP BY 1,2
        ORDER BY 1,2
        """
    )
    if actual.empty:
        return actual
    start_date = str(actual["date"].min())
    end_date = str(actual["date"].max())
    strategy = query(
        """
        SELECT snapshot_date AS date,
               CASE dimension_key
                    WHEN 'bill_type:silver' THEN '银行承兑汇票'
                    ELSE '商业承兑汇票' END AS bill_type,
               holding_amount_cents/10000000000.0 AS strategy_balance
        FROM daily_snapshots
        WHERE dimension_key IN ('bill_type:silver','bill_type:commercial')
          AND snapshot_date BETWEEN ? AND ?
        """,
        (start_date, end_date),
    )
    flows = query(
        """
        WITH sold_by_bill AS (
            SELECT bill_id, SUM(amount_cents) AS sold_cents
            FROM trades WHERE trade_type='sell' GROUP BY bill_id
        ),
        flow_rows AS (
            SELECT buy_date AS date, bill_type,
                   face_value_cents AS debit_cents, 0 AS credit_cents
            FROM bills
            WHERE buy_date BETWEEN ? AND ?
            UNION ALL
            SELECT t.decision_date, b.bill_type,
                   0, t.amount_cents
            FROM trades t JOIN bills b ON b.id=t.bill_id
            WHERE t.trade_type='sell'
              AND t.decision_date BETWEEN ? AND ?
            UNION ALL
            SELECT b.adjusted_maturity_date, b.bill_type, 0,
                   MAX(0, b.face_value_cents-COALESCE(s.sold_cents,0))
            FROM bills b
            LEFT JOIN sold_by_bill s ON s.bill_id=b.id
            WHERE b.adjusted_maturity_date BETWEEN ? AND ?
        )
        SELECT date,
               CASE bill_type WHEN 'silver' THEN '银行承兑汇票'
                    ELSE '商业承兑汇票' END AS bill_type,
               SUM(debit_cents)/10000000000.0 AS strategy_debit,
               SUM(credit_cents)/10000000000.0 AS strategy_credit
        FROM flow_rows
        GROUP BY 1,2
        """,
        (
            start_date,
            end_date,
            start_date,
            end_date,
            start_date,
            end_date,
        ),
    )
    comparison = actual.merge(
        strategy,
        on=["date", "bill_type"],
        how="left",
    ).merge(flows, on=["date", "bill_type"], how="left")
    numeric = [
        "strategy_balance",
        "strategy_debit",
        "strategy_credit",
    ]
    comparison[numeric] = comparison[numeric].fillna(0.0)
    comparison["date"] = pd.to_datetime(comparison["date"])
    comparison["余额偏差"] = (
        comparison["actual_balance"] - comparison["strategy_balance"]
    )
    comparison["借方偏差"] = (
        comparison["actual_debit"] - comparison["strategy_debit"]
    )
    comparison["贷方偏差"] = (
        comparison["actual_credit"] - comparison["strategy_credit"]
    )
    return comparison


def render_actual_scale_comparison() -> None:
    st.subheader("实际规模回溯")
    st.caption(
        "日终余额比较头寸路径；借方发生额与策略买入比较，贷方发生额与"
        "策略卖出及到期结清合计比较。暂不考虑期限结构。"
    )
    u1, u2 = st.columns([2, 1])
    uploaded = u1.file_uploader(
        "导入每日科目余额与借贷发生额",
        type=["xlsx", "csv"],
        key="actual_scale_upload",
    )
    unit = u2.selectbox(
        "文件金额单位",
        ["亿元", "万元", "元"],
        key="actual_scale_unit",
    )
    multiplier = {"元": 1.0, "万元": 10_000.0, "亿元": YUAN_PER_YI}[unit]
    st.caption("必填列：日期、科目编码、借方发生额、贷方发生额、日终余额。")
    if uploaded is not None and st.button("导入实际规模数据"):
        try:
            rows = parse_actual_scale_file(uploaded, multiplier)
            database = BillDatabase(database_path)
            database.initialize()
            database.upsert_actual_daily_balances(rows)
            st.success(f"已导入 {len(rows):,} 条科目日数据。")
        except Exception as exc:
            st.error(f"实际规模导入失败：{exc}")
    if not database_path.exists():
        return
    BillDatabase(database_path).initialize()
    comparison = load_actual_strategy_comparison()
    if comparison.empty:
        st.info("尚未导入实际科目余额数据。")
        return
    types = sorted(comparison["bill_type"].unique())
    selected = st.multiselect(
        "回溯票据类型",
        types,
        default=types,
        key="actual_scale_types",
    )
    filtered = comparison[comparison["bill_type"].isin(selected)].copy()
    balance_long = filtered.melt(
        id_vars=["date", "bill_type"],
        value_vars=["actual_balance", "strategy_balance"],
        var_name="口径",
        value_name="余额（亿元）",
    )
    balance_long["系列"] = (
        balance_long["bill_type"]
        + "｜"
        + balance_long["口径"].map(
            {"actual_balance": "实际", "strategy_balance": "策略"}
        )
    )
    st.line_chart(
        balance_long.pivot_table(
            index="date",
            columns="系列",
            values="余额（亿元）",
            aggfunc="sum",
        )
    )
    deviation = filtered.pivot_table(
        index="date",
        columns="bill_type",
        values=["借方偏差", "贷方偏差"],
        aggfunc="sum",
    )
    deviation.columns = [
        "｜".join(str(part) for part in column)
        for column in deviation.columns
    ]
    st.bar_chart(deviation)
    st.dataframe(
        filtered.rename(
            columns={
                "date": "日期",
                "bill_type": "票据类型",
                "actual_balance": "实际余额（亿元）",
                "strategy_balance": "策略余额（亿元）",
                "actual_debit": "实际借方（亿元）",
                "strategy_debit": "策略买入（亿元）",
                "actual_credit": "实际贷方（亿元）",
                "strategy_credit": "策略卖出+到期（亿元）",
                "余额偏差": "余额偏差（亿元）",
                "借方偏差": "借方偏差（亿元）",
                "贷方偏差": "贷方偏差（亿元）",
            }
        ),
        width="stretch",
        hide_index=True,
    )


def render_manual() -> None:
    with st.expander("界面使用手册", expanded=False):
        st.markdown(
            """
            使用顺序建议：

            1. 经营总览：先看底盘、最近跑批和应急告警。
            2. 场景配置与跑批：确认日期、逐月目标、季末硬约束和日限额后启动。
            3. 市场与自然现金流：把利率、被动流入和实际结清现金流放在同一时间轴上。
            4. 资产底盘：查看来源、类型、重点领域、到期和表内 RWA。
            5. 未来最优策略：上方看利率，下方看每日买卖，并按期限、类型或来源切换。
            6. 约束与应急：查看 C1—C9 及不可行时的最小松弛诊断。
            7. 收益与归因：独立重算利息、非息、资金收益、负债成本和浮盈变化。
            8. 执行与审计：下钻交易、生命周期和隔离数据。

            当前 LP 组已按来源、类型、到期日、整数 bp 利率、重点领域聚合，组内经济属性同质，因此不再需要打分卡。执行层只做账本分配：按票据 ID 稳定排序，优先整票卖，最后一张允许部分卖出。

            每日卖出限额 C6 是全口径合计：存量卖出、当日直贴流入后卖出、当日转贴流入后卖出、当日主动转贴买入后卖出，都会占用同一个日卖出限额。

            主动买入期限按实际结清月份归族。合同到期日顺延后若跨月，该金额进入下一期限族；族内按符合条件的合同到期自然日均匀分配。
            """
        )


def replay_return(start: date, end: date):
    database = BillDatabase(database_path)
    connection = database.connect()
    try:
        bill_rows = connection.execute(
            """
            SELECT * FROM bills
            WHERE buy_date <= ? AND adjusted_maturity_date >= ?
            """,
            (end.isoformat(), start.isoformat()),
        ).fetchall()
        sale_rows = connection.execute(
            """
            SELECT * FROM trades
            WHERE trade_type='sell'
              AND decision_date BETWEEN ? AND ?
            ORDER BY id
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()
    finally:
        connection.close()
    bills = [
        ReplayBill(
            bill_id=row["id"],
            project_code=int(row["project_code"]),
            source=Source(row["source"]),
            bill_type=BillType(row["bill_type"]),
            face_value=int(row["face_value_cents"]) / 100.0,
            buy_rate=float(row["buy_rate"]),
            buy_date=date.fromisoformat(row["buy_date"]),
            adjusted_maturity_date=date.fromisoformat(
                row["adjusted_maturity_date"]
            ),
            is_key_sector=bool(row["is_key_sector"]),
        )
        for row in bill_rows
    ]
    sales = [
        ReplayTrade(
            decision_date=date.fromisoformat(row["decision_date"]),
            bill_id=row["bill_id"],
            amount=int(row["amount_cents"]) / 100.0,
            market_rate=float(row["market_rate"]),
        )
        for row in sale_rows
    ]
    rates = RateRepository(database)
    config = load_config()
    return ReplayValidator().replay(
        start=start,
        end=end,
        bills=bills,
        sales=sales,
        dr001=rates.daily_dr001(start, end),
        market_rates=rates.daily_transfer_curve(start, end),
        constraints=build_constraint_schedule(
            config,
            start,
            (end - start).days + 1,
            evaluation_end=end,
        ),
    )


if page == "场景配置与跑批":
    st.title("场景配置与跑批")
    render_manual()
    saved = load_config()

    st.subheader("1. 日期与跑批范围")
    d1, d2, d3 = st.columns(3)
    start_date = d1.date_input("起始日期", value=saved.start_date)
    batch_end = d2.date_input("跑批结束日期", value=saved.start_date)
    evaluation_end = d3.date_input(
        "收益评价截止日",
        value=saved.evaluation_end or date(2025, 6, 30),
    )

    st.subheader("2. 规模与日交易限额")
    s1, s2, s3, s4 = st.columns(4)
    horizon_days = s1.number_input(
        "无截止日时备用窗口（天）",
        1,
        365,
        saved.horizon_days,
    )
    total_scale = s2.number_input(
        "总规模上限（亿元）",
        0.0,
        value=saved.total_scale / YUAN_PER_YI,
    )
    daily_buy_limit = s3.number_input(
        "每日转贴买入限额（亿元）",
        0.0,
        value=saved.daily_buy_limit / YUAN_PER_YI,
    )
    daily_sell_limit = s4.number_input(
        "每日卖出限额（亿元）",
        0.0,
        value=saved.daily_sell_limit / YUAN_PER_YI,
    )

    st.subheader("3. 月末余额目标")
    has_saved_month_schedule = bool(saved.month_end_balance_schedule) or (
        saved.month_end_balance is not None
    )
    month_rows = pd.DataFrame(
        [
            {
                "月末日期": day.strftime(DATE_DISPLAY_FORMAT),
                "是否生效": (
                    day in saved.month_end_balance_schedule
                    or saved.month_end_balance is not None
                    or (
                        not has_saved_month_schedule
                        and day in DEFAULT_MONTH_END_BALANCE_TARGETS_YI
                    )
                ),
                "目标余额（亿元）": (
                    saved.month_end_balance_schedule.get(
                        day,
                        saved.month_end_balance
                        or (
                            DEFAULT_MONTH_END_BALANCE_TARGETS_YI.get(day, 0.0)
                            * YUAN_PER_YI
                        ),
                    )
                    / YUAN_PER_YI
                ),
                "_date": day.isoformat(),
            }
            for day in month_ends_between(start_date, evaluation_end)
        ]
    )
    edited_months = st.data_editor(
        month_rows,
        width="stretch",
        hide_index=True,
        disabled=["月末日期", "_date"],
        column_config={"_date": None},
        key="month_end_editor",
    )

    st.subheader("4. 季末硬约束")
    q1, q2, q3, q4 = st.columns(4)
    enable_on_rwa = q1.checkbox(
        "启用季末表内 RWA 上限",
        value=saved.on_balance_rwa_limit is not None,
    )
    on_rwa = q1.number_input(
        "表内 RWA 上限（亿元）",
        0.0,
        value=(saved.on_balance_rwa_limit or 0.0) / YUAN_PER_YI,
        disabled=not enable_on_rwa,
    )
    enable_off_rwa = q2.checkbox(
        "启用季末表外 RWA 上限",
        value=saved.off_balance_rwa_limit is not None,
    )
    off_rwa = q2.number_input(
        "表外 RWA 上限（亿元）",
        0.0,
        value=(saved.off_balance_rwa_limit or 0.0) / YUAN_PER_YI,
        disabled=not enable_off_rwa,
    )
    enable_total_rwa = q3.checkbox(
        "启用季末表内外 RWA 总上限",
        value=saved.total_rwa_limit is not None,
    )
    total_rwa = q3.number_input(
        "表内外 RWA 总上限（亿元）",
        0.0,
        value=(saved.total_rwa_limit or 0.0) / YUAN_PER_YI,
        disabled=not enable_total_rwa,
    )
    enable_key = q4.checkbox(
        "启用季末重点领域最低余额",
        value=saved.key_sector_minimum is not None,
    )
    key_minimum = q4.number_input(
        "重点领域最低余额（亿元）",
        0.0,
        value=(saved.key_sector_minimum or 0.0) / YUAN_PER_YI,
        disabled=not enable_key,
    )

    st.subheader("5. 组内落票规则")
    st.info(
        "同一 LP 组内票据在来源、类型、到期日、整数 bp 利率、重点领域与 "
        "RWA 权重上同质。执行层只负责把 LP 金额稳定落到票据 ID：按票据 ID "
        "排序，优先整票卖，最后一张允许部分卖出。"
    )

    month_schedule = {
        date.fromisoformat(str(row["_date"])): float(
            row["目标余额（亿元）"]
        )
        * YUAN_PER_YI
        for _, row in edited_months.iterrows()
        if bool(row["是否生效"])
    }
    config = RuntimeConfig(
        start_date=start_date,
        horizon_days=int(horizon_days),
        evaluation_end=evaluation_end,
        total_scale=total_scale * YUAN_PER_YI,
        month_end_balance=None,
        month_end_balance_schedule=month_schedule,
        on_balance_rwa_limit=(
            on_rwa * YUAN_PER_YI if enable_on_rwa else None
        ),
        off_balance_rwa_limit=(
            off_rwa * YUAN_PER_YI if enable_off_rwa else None
        ),
        total_rwa_limit=(
            total_rwa * YUAN_PER_YI if enable_total_rwa else None
        ),
        daily_buy_limit=daily_buy_limit * YUAN_PER_YI,
        daily_sell_limit=daily_sell_limit * YUAN_PER_YI,
        key_sector_minimum=(
            key_minimum * YUAN_PER_YI if enable_key else None
        ),
        spread_weight=saved.spread_weight,
        remaining_term_weight=saved.remaining_term_weight,
        rwa_penalty_weight=saved.rwa_penalty_weight,
    )

    a, b = st.columns([1, 1])
    if a.button("保存参数", type="primary"):
        save_config(config)
        st.success("参数已保存到 SQLite，CLI 和界面跑批会读取同一版本。")

    if b.button("开始跑批"):
        try:
            save_config(config)
            database = BillDatabase(database_path)
            service = BillAgentService(
                database,
                DEFAULT_CHINA_CALENDAR,
                rate_repository=RateRepository(database),
                score_weights=config.score_weights,
            )
            runner = SimulationRunner(
                database,
                service,
                lambda day, horizon: build_constraint_schedule(
                    config,
                    day,
                    horizon,
                    evaluation_end=evaluation_end,
                ),
                horizon_days=config.horizon_days,
                evaluation_end=evaluation_end,
            )
            rows = runner.run(start_date, batch_end, initial_cash=0.0)
            st.success(f"跑批完成：{len(rows)} 个自然日。")
        except Exception as exc:  # UI boundary: show full business failure.
            st.error(f"跑批失败：{exc}")

elif page == "市场与自然现金流":
    st.title("市场与自然现金流")
    st.markdown(
        '<div class="section-note">查看国股转贴市场利率，界面统一按 % 展示、保留两位小数；实际和预测数据保留在同一张曲线里。</div>',
        unsafe_allow_html=True,
    )
    rates = load_transfer_rates()
    if rates.empty:
        st.warning("尚未导入利率数据。")
        saved = load_config()
        market_start = saved.start_date
        market_end = saved.evaluation_end or date(2025, 6, 30)
    else:
        min_day = rates["rate_date"].min().date()
        max_day = rates["rate_date"].max().date()
        c1, c2 = st.columns(2)
        market_start = c1.date_input("开始日期", value=min_day)
        market_end = c2.date_input(
            "结束日期",
            value=min(max_day, date(2025, 6, 30)),
        )
        available_tenors = sorted(rates["tenor"].unique())
        selected = st.multiselect(
            "期限",
            available_tenors,
            default=[t for t in DEFAULT_TENORS if t in set(available_tenors)],
        )
        filtered = rates[
            (rates["rate_date"].dt.date >= market_start)
            & (rates["rate_date"].dt.date <= market_end)
            & (rates["tenor"].isin(selected))
        ]
        chart = filtered.pivot(
            index="rate_date",
            columns="tenor",
            values="利率（%）",
        )
        st.line_chart(chart)
        st.caption("利率单位：%。例如 1.50 表示年化 1.50%。极端零利率按原值保留。")

    st.subheader("被动流入与自然到期")
    natural = query(
        """
        SELECT buy_date AS flow_date, '被动流入' AS flow_type,
               bill_type, SUM(face_value_cents)/100.0 AS amount
        FROM bills
        WHERE project_code <> 12601
        GROUP BY 1,2,3
        UNION ALL
        SELECT adjusted_maturity_date AS flow_date, '实际结清' AS flow_type,
               bill_type, SUM(face_value_cents)/100.0 AS amount
        FROM bills
        GROUP BY 1,2,3
        """
    )
    if natural.empty:
        st.info("尚无被动流入或到期现金流数据。")
    else:
        natural["日期"] = pd.to_datetime(natural["flow_date"])
        natural = natural[
            (natural["日期"].dt.date >= market_start)
            & (natural["日期"].dt.date <= market_end)
        ].copy()
        natural = label_types(natural)
        natural["金额（亿元）"] = natural["amount"] / YUAN_PER_YI
        natural["现金流"] = natural["flow_type"].map(
            {"被动流入": "被动流入（规模上升）", "实际结清": "到期兑付（规模下降）"}
        )
        natural["展示金额（亿元）"] = natural.apply(
            lambda row: (
                row["金额（亿元）"]
                if row["flow_type"] == "被动流入"
                else -row["金额（亿元）"]
            ),
            axis=1,
        )
        natural_chart = natural.pivot_table(
            index="日期",
            columns="现金流",
            values="展示金额（亿元）",
            aggfunc="sum",
        )
        st.bar_chart(natural_chart)
        st.caption("到期日使用顺延后的实际结清日；正值为资金流入，负值为资金流出。")

elif page == "到期分布":
    st.title("到期分布")
    maturity = query(
        """
        SELECT adjusted_maturity_date, bill_type,
               SUM(remaining_face_value_cents)/100.0 AS amount
        FROM bills
        WHERE status='holding'
        GROUP BY 1,2
        ORDER BY 1,2
        """
    )
    if maturity.empty:
        st.warning("暂无持仓数据。")
    else:
        maturity["adjusted_maturity_date"] = pd.to_datetime(
            maturity["adjusted_maturity_date"]
        )
        min_day = maturity["adjusted_maturity_date"].min().date()
        max_day = maturity["adjusted_maturity_date"].max().date()
        c1, c2, c3 = st.columns(3)
        start = c1.date_input("到期开始日", value=min_day)
        end = c2.date_input("到期结束日", value=min(max_day, date(2025, 6, 30)))
        granularity = c3.selectbox("展示粒度", ["按月", "按日"])
        filtered = maturity[
            (maturity["adjusted_maturity_date"].dt.date >= start)
            & (maturity["adjusted_maturity_date"].dt.date <= end)
        ].copy()
        filtered["金额（亿元）"] = filtered["amount"] / YUAN_PER_YI
        filtered = label_types(filtered)
        filtered["日期"] = (
            filtered["adjusted_maturity_date"].dt.strftime("%Y-%m")
            if granularity == "按月"
            else filtered["adjusted_maturity_date"].dt.strftime("%Y-%m-%d")
        )
        pivot = filtered.pivot_table(
            index="日期",
            columns="票据类型",
            values="金额（亿元）",
            aggfunc="sum",
        )
        st.bar_chart(pivot)
        st.dataframe(
            filtered[["日期", "票据类型", "金额（亿元）"]],
            width="stretch",
            hide_index=True,
        )

elif page == "资产底盘":
    st.title("资产底盘")
    render_page_intro(
        "BALANCE SHEET · 资产剖面",
        "从真实时点余额出发，切换直贴/转贴、银行承兑汇票/商业承兑汇票、实际结清期限等观察口径；"
        "余额、平均买入利率与平均剩余期限使用同一组筛选条件。",
    )
    asset_config = load_config()
    asset_date = st.date_input(
        "观察日",
        value=asset_config.start_date,
        key="asset_observation_date",
    )
    structure = query(
        """
        WITH sold AS (
            SELECT bill_id, SUM(amount_cents) AS sold_cents
            FROM trades
            WHERE trade_type='sell' AND decision_date <= ?
            GROUP BY bill_id
        ),
        exposure AS (
            SELECT b.source, b.bill_type, b.is_key_sector, b.project_code,
                   b.buy_rate, b.adjusted_maturity_date,
                   b.face_value_cents - COALESCE(s.sold_cents,0) AS amount_cents
            FROM bills b
            LEFT JOIN sold s ON s.bill_id=b.id
            WHERE b.buy_date <= ?
              AND b.adjusted_maturity_date > ?
        )
        SELECT source, bill_type, is_key_sector, project_code, buy_rate,
               adjusted_maturity_date,
               COUNT(*) AS bill_count,
               SUM(amount_cents)/100.0 AS amount
        FROM exposure
        WHERE amount_cents > 0
        GROUP BY 1,2,3,4,5,6
        ORDER BY 1,2,6
        """,
        (
            asset_date.isoformat(),
            asset_date.isoformat(),
            asset_date.isoformat(),
        ),
    )
    if structure.empty:
        st.warning("暂无持仓数据。")
    else:
        structure["rwa_ratio"] = structure.apply(
            lambda row: on_balance_rwa_ratio(
                str(row["source"]),
                str(row["bill_type"]),
            ),
            axis=1,
        )
        structure = prepare_asset_snapshot(structure, asset_date)

        source_values = sorted(structure["来源"].dropna().unique())
        type_values = sorted(structure["票据类型"].dropna().unique())
        term_order = ["当月", "1M", "2M", "3M", "4M", "5M", "6M", "6M以上"]
        term_values = [
            value for value in term_order if value in set(structure["期限"])
        ]
        with st.container(border=True):
            st.caption("观察范围")
            f1, f2, f3 = st.columns(3)
            selected_sources = f1.multiselect(
                "业务来源",
                source_values,
                default=source_values,
                key="asset_source_filter",
            )
            selected_types = f2.multiselect(
                "票据类型",
                type_values,
                default=type_values,
                key="asset_type_filter",
            )
            selected_terms = f3.multiselect(
                "实际结清期限",
                term_values,
                default=term_values,
                key="asset_term_filter",
            )
        filtered_structure = structure[
            structure["来源"].isin(selected_sources)
            & structure["票据类型"].isin(selected_types)
            & structure["期限"].isin(selected_terms)
        ].copy()
        if filtered_structure.empty:
            st.warning("当前筛选组合没有持仓。")
            st.stop()

        total_balance = float(filtered_structure["余额（亿元）"].sum())
        average_rate = float(
            filtered_structure["利率加权金额"].sum() / total_balance
        )
        average_days = float(
            filtered_structure["剩余天数加权金额"].sum() / total_balance
        )
        first, second, third, fourth, fifth = st.columns(5)
        first.metric(
            f"{asset_date:%y/%m/%d} 余额",
            f"{total_balance:,.2f} 亿元",
        )
        second.metric(
            "票据张数",
            f"{int(filtered_structure.bill_count.sum()):,}",
        )
        third.metric("平均买入利率", f"{average_rate:,.2f}%")
        fourth.metric("平均剩余期限", f"{average_days:,.0f} 天")
        fifth.metric(
            "表内RWA（简化）",
            f"{filtered_structure['表内RWA（亿元）'].sum():,.2f} 亿元",
        )

        st.subheader("持仓结构剖面")
        d1, d2 = st.columns([1, 1])
        dimension_options = [
            "产品",
            "来源",
            "票据类型",
            "期限",
            "重点领域",
            "科目",
        ]
        primary_dimension = d1.selectbox(
            "横轴维度",
            dimension_options,
            index=0,
            key="asset_primary_dimension",
        )
        color_options = [
            value for value in dimension_options if value != primary_dimension
        ]
        default_color = (
            color_options.index("期限") if "期限" in color_options else 0
        )
        color_dimension = d2.selectbox(
            "堆积颜色",
            color_options,
            index=default_color,
            key="asset_color_dimension",
        )
        asset_view = aggregate_asset_view(
            filtered_structure,
            primary_dimension,
            color_dimension,
        )
        asset_chart = {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": asset_view.to_dict("records")},
            "height": 370,
            "mark": {
                "type": "bar",
                "cornerRadiusTopLeft": 2,
                "cornerRadiusTopRight": 2,
            },
            "encoding": {
                "x": {
                    "field": "观察维度",
                    "type": "nominal",
                    "title": primary_dimension,
                    "sort": (
                        term_order if primary_dimension == "期限" else None
                    ),
                    "axis": {"labelAngle": 0, "labelLimit": 180},
                },
                "y": {
                    "field": "余额（亿元）",
                    "type": "quantitative",
                    "title": "持仓余额（亿元）",
                },
                "color": {
                    "field": "图例",
                    "type": "nominal",
                    "title": color_dimension,
                    "scale": {
                        "range": [
                            "#147d92",
                            "#df6c32",
                            "#e7a72f",
                            "#496a93",
                            "#83a95c",
                            "#856a9d",
                            "#9d6b53",
                            "#5f8096",
                        ]
                    },
                },
                "order": {"field": "图例", "sort": "ascending"},
                "tooltip": [
                    {"field": "观察维度", "title": primary_dimension},
                    {"field": "图例", "title": color_dimension},
                    {
                        "field": "余额（亿元）",
                        "type": "quantitative",
                        "format": ",.2f",
                    },
                    {
                        "field": "平均买入利率（%）",
                        "type": "quantitative",
                        "format": ".2f",
                    },
                    {
                        "field": "平均剩余期限（天）",
                        "type": "quantitative",
                        "format": ".0f",
                    },
                    {
                        "field": "表内RWA（亿元）",
                        "type": "quantitative",
                        "format": ",.2f",
                    },
                ],
            },
            "config": {
                "background": "#ffffff",
                "view": {"stroke": None},
                "axis": {
                    "gridColor": "#e8edf2",
                    "domainColor": "#9aabba",
                    "labelColor": "#4f6074",
                    "titleColor": "#22364e",
                },
                "legend": {
                    "labelColor": "#4f6074",
                    "titleColor": "#22364e",
                    "orient": "bottom",
                },
            },
        }
        st.vega_lite_chart(spec=asset_chart, use_container_width=True)
        st.markdown(
            '<div class="chart-caption">每个柱体均保留余额、平均买入利率、平均剩余期限与简化表内RWA的悬浮明细。</div>',
            unsafe_allow_html=True,
        )

        st.subheader("结构明细")
        st.dataframe(
            asset_view[
                [
                    "观察维度",
                    "图例",
                    "余额（亿元）",
                    "票据张数",
                    "平均买入利率（%）",
                    "平均剩余期限（天）",
                    "表内RWA（亿元）",
                ]
            ].sort_values("余额（亿元）", ascending=False),
            width="stretch",
            hide_index=True,
        )

elif page == "未来最优策略":
    st.title("未来最优策略")
    render_page_intro(
        "FORWARD BOOK · 决策时间轴",
        "同一条时间轴上联读市场利率、每日产品调仓与实际结清期限。"
        "买入向上、卖出向下；先看单日未来预案，再用滚动执行路径检验真正落地结果。",
    )
    saved = load_config()
    trades = load_trades()
    daily_operations = load_strategy_operations()
    operation_details = load_operation_details()
    rolling_operations = (
        operation_details if not operation_details.empty else daily_operations
    )
    planned_operations = load_planned_operations()
    standard_answer = load_standard_answer()
    planned_holdings = pd.DataFrame()
    maturity_schedule = load_future_maturity_schedule()
    standard_label = "标准答案（180天满血）"
    source_options = []
    if not standard_answer.empty and not planned_operations.empty:
        source_options.append(standard_label)
    source_options.append("滚动执行路径")
    if not planned_operations.empty:
        source_options.append("单日未来预案")

    if not standard_answer.empty:
        answer = standard_answer.iloc[0]
        st.markdown(
            f"""
            <div class="standard-answer-band">
                <div class="standard-answer-tag">Standard answer · Full fidelity</div>
                <div class="standard-answer-title">180天最优策略已完成精确求解</div>
                <div class="standard-answer-meta">
                    {display_date(answer["decision_date"])} → {display_date(answer["evaluation_end"])}
                    · 1bp利率精度 · 日度实际结清日 · 硬约束不自动放松
                    · {answer["solver"]} · {answer["solver_status"]}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        a1, a2, a3, a4, a5 = st.columns(5)
        a1.metric("综合收益（万元）", f"{answer['objective'] / 10_000:,.2f}")
        a2.metric("累计买入（亿元）", f"{answer['total_buy'] / YUAN_PER_YI:,.2f}")
        a3.metric("累计卖出（亿元）", f"{answer['total_sell'] / YUAN_PER_YI:,.2f}")
        a4.metric("期末现金（亿元）", f"{answer['terminal_cash'] / YUAN_PER_YI:,.2f}")
        a5.metric("端到端耗时", f"{answer['total_seconds'] / 60:,.2f} 分钟")
        st.caption(
            f"模型指纹：{int(answer['variable_count']):,} 个变量 · "
            f"{int(answer['equality_count'] + answer['inequality_count']):,} 条约束 · "
            f"{int(answer['nonzero_count']):,} 个非零元 · "
            f"{int(answer['group_count']):,} 个同质组"
        )
        report_dir = standard_report_dir()
        report_files = [
            ("下载综合收益报告", report_dir / "180天满血标准答案综合收益报告.md", "text/markdown"),
            ("下载每日汇总CSV", report_dir / "180天满血标准答案_每日汇总.csv", "text/csv"),
            ("下载产品期限流量CSV", report_dir / "180天满血标准答案_每日产品期限流量.csv", "text/csv"),
            ("下载产品期限余额CSV", report_dir / "180天满血标准答案_每日产品期限余额.csv", "text/csv"),
            ("下载完整操作明细CSV", report_dir / "180天满血标准答案_逐日操作明细.csv", "text/csv"),
        ]
        existing_reports = [(label, path, mime) for label, path, mime in report_files if path.exists()]
        if existing_reports:
            cols = st.columns(len(existing_reports))
            for column, (label, path, mime) in zip(cols, existing_reports):
                column.download_button(
                    label,
                    path.read_bytes(),
                    file_name=path.name,
                    mime=mime,
                )
        daily_path = load_standard_daily_path()
        if not daily_path.empty:
            st.subheader("标准答案每日经营路径")
            st.dataframe(daily_path, width="stretch", hide_index=True, height=360)
            st.caption(
                "利息收入和利息支出已拆分票据/现金口径；非息净收入当前按已实现卖出价差收入列示。"
            )

    view_source = st.radio(
        "策略口径",
        source_options,
        horizontal=True,
        help="滚动执行路径是每日实际落地后的路径；单日未来预案是某个决策日站在当天看到的完整未来计划。",
    )
    operations = rolling_operations
    selected_plan = None
    if view_source in (standard_label, "单日未来预案"):
        plan_dates = sorted(planned_operations["决策日"].unique())
        if view_source == standard_label:
            selected_plan = str(standard_answer.iloc[0]["decision_date"])
        else:
            selected_plan = st.selectbox("选择决策日预案", plan_dates)
        operations = planned_operations[
            planned_operations["决策日"] == selected_plan
        ].copy()
    rates = load_transfer_rates()
    if trades.empty and operations.empty:
        st.warning("暂无优化成交结果。")
    else:
        st.caption(
            "当前口径｜"
            + (
                "单个决策日基于当时底盘与预测形成的完整未来最优路径"
                if view_source == "单日未来预案"
                else "每天重算并只执行当日动作后形成的真实滚动路径"
            )
        )
        date_candidates: list[date] = []
        if not operations.empty:
            date_candidates.extend(
                [
                    operations["日期"].min().date(),
                    operations["日期"].max().date(),
                ]
            )
        if not trades.empty:
            date_candidates.extend(
                [
                    trades["decision_date"].min().date(),
                    trades["decision_date"].max().date(),
                ]
            )
        cutoff = saved.evaluation_end or max(date_candidates)
        with st.container(border=True):
            st.caption("全局观察窗口")
            c1, c2 = st.columns(2)
            start = c1.date_input(
                "操作开始日",
                value=min(date_candidates),
            )
            end = c2.date_input("操作截止日", value=cutoff)
        st.subheader("第一层｜总体规模与收益观察")
        layer_operations = operations[
            (operations["日期"].dt.date >= start)
            & (operations["日期"].dt.date <= end)
        ].copy()
        if layer_operations.empty:
            st.info("所选区间暂无策略操作。")
        else:
            operation_pivot = layer_operations.pivot_table(
                index="日期",
                columns="操作类型",
                values="金额（亿元）",
                aggfunc="sum",
                fill_value=0.0,
            )
            for column in ("被动买入", "主动买入", "卖出"):
                if column not in operation_pivot:
                    operation_pivot[column] = 0.0
            operation_pivot["买入合计"] = (
                operation_pivot["被动买入"] + operation_pivot["主动买入"]
            )
            operation_pivot["卖出合计"] = -operation_pivot["卖出"]
            operation_pivot["净买入"] = (
                operation_pivot["买入合计"] - operation_pivot["卖出合计"]
            )
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("买入合计（亿元）", f"{operation_pivot['买入合计'].sum():,.2f}")
            k2.metric("卖出合计（亿元）", f"{operation_pivot['卖出合计'].sum():,.2f}")
            k3.metric("净买入（亿元）", f"{operation_pivot['净买入'].sum():,.2f}")
            k4.metric(
                "已实现非息收入（万元）",
                f"{(trades['realized_pnl'].sum() if not trades.empty else 0.0) / 10_000:,.2f}",
            )
            st.bar_chart(operation_pivot[["买入合计", "卖出合计", "净买入"]])
        st.caption(
            "收益观察：本页展示已实现非息收入；完整综合收益仍以“收益与归因”的独立重算为准。"
        )

        st.subheader("第二层｜四大产品规模")
        if not layer_operations.empty and "产品结构" in layer_operations:
            product_scale = layer_operations.pivot_table(
                index="日期",
                columns="产品结构",
                values="金额（亿元）",
                aggfunc="sum",
                fill_value=0.0,
            )
            st.bar_chart(product_scale)
        else:
            st.info("暂无产品操作规模。")

        st.subheader("第三层｜期限产品规模")
        if not layer_operations.empty and "实际结清期限" in layer_operations:
            tenor_scale = layer_operations.pivot_table(
                index="日期",
                columns="实际结清期限",
                values="金额（亿元）",
                aggfunc="sum",
                fill_value=0.0,
            )
            st.bar_chart(tenor_scale)
        else:
            st.info("暂无期限操作规模。")

        st.subheader("第四层｜自定义参数查看规模变化")
        with st.container(border=True):
            st.caption("筛选后查看每日买卖、期限和产品结构")
            c3, c4 = st.columns([1.4, 1.4])
            available_tenors = (
                sorted(rates["tenor"].unique()) if not rates.empty else []
            )
            selected_tenors = c3.multiselect(
                "利率期限",
                available_tenors,
                default=[
                    tenor
                    for tenor in DEFAULT_TENORS
                    if tenor in set(available_tenors)
                ],
            )
            selected_actions = c4.multiselect(
                "操作方向",
                list(ACTION_DETAIL),
                default=list(ACTION_DETAIL),
            )
            f1, f2, f3 = st.columns(3)
            selected_terms = f1.multiselect(
                "实际结清期限",
                sorted(operations["实际结清期限"].dropna().unique())
                if "实际结清期限" in operations
                else [],
                default=(
                    sorted(operations["实际结清期限"].dropna().unique())
                    if "实际结清期限" in operations
                    else []
                ),
            )
            selected_types = f2.multiselect(
                "票据类型",
                sorted(operations["票据类型"].dropna().unique())
                if "票据类型" in operations
                else [],
                default=(
                    sorted(operations["票据类型"].dropna().unique())
                    if "票据类型" in operations
                    else []
                ),
            )
            selected_sources = f3.multiselect(
                "来源",
                sorted(operations["来源"].dropna().unique())
                if "来源" in operations
                else [],
                default=(
                    sorted(operations["来源"].dropna().unique())
                    if "来源" in operations
                    else []
                ),
            )
        if "实际结清期限" in operations:
            operations = operations[
                operations["实际结清期限"].isin(selected_terms)
                & operations["票据类型"].isin(selected_types)
                & operations["来源"].isin(selected_sources)
            ]

        st.subheader("利率—策略联动图")
        render_strategy_chart(
            rates,
            operations,
            start=start,
            end=end,
            tenors=selected_tenors,
            actions=selected_actions,
        )
        st.markdown(
            '<div class="chart-caption">上层是实际/预测利率；中层按产品拆分每日买卖；下层按实际结清期限拆分。三层共享日期轴。</div>',
            unsafe_allow_html=True,
        )

        op_filtered = operations[
            (operations["日期"].dt.date >= start)
            & (operations["日期"].dt.date <= end)
            & (operations["操作类型"].isin(selected_actions))
        ].copy()
        op_summary = op_filtered.pivot_table(
            index="操作类型",
            values="绝对金额（亿元）",
            aggfunc="sum",
        )
        passive_buy = float(op_summary.loc["被动买入"].iloc[0]) if "被动买入" in op_summary.index else 0.0
        active_buy = float(op_summary.loc["主动买入"].iloc[0]) if "主动买入" in op_summary.index else 0.0
        sell_amount_yi = float(op_summary.loc["卖出"].iloc[0]) if "卖出" in op_summary.index else 0.0
        realized_pnl = (
            trades.loc[
                (trades["decision_date"].dt.date >= start)
                & (trades["decision_date"].dt.date <= end),
                "realized_pnl",
            ].sum()
            if not trades.empty
            else 0.0
        )
        first, second, third, fourth = st.columns(4)
        first.metric("被动买入（亿元）", f"{passive_buy:,.2f}")
        second.metric("主动买入（亿元）", f"{active_buy:,.2f}")
        third.metric("卖出合计（亿元）", f"{sell_amount_yi:,.2f}")
        fourth.metric("已实现非息收入（万元）", f"{realized_pnl / 10_000:,.2f}")

        st.subheader("每日买卖清单")
        daily_index = pd.DataFrame(
            {"日期": pd.date_range(start=start, end=end, freq="D")}
        )
        daily_amounts = (
            op_filtered.pivot_table(
                index="日期",
                columns="操作类型",
                values="金额（亿元）",
                aggfunc="sum",
                fill_value=0.0,
            )
            .reset_index()
        )
        daily_table = daily_index.merge(daily_amounts, on="日期", how="left")
        maturity_daily = (
            maturity_schedule[
                (maturity_schedule["日期"].dt.date >= start)
                & (maturity_schedule["日期"].dt.date <= end)
            ]
            .pivot_table(
                index="日期",
                columns="到期月份",
                values="到期金额（亿元）",
                aggfunc="sum",
                fill_value=0.0,
            )
            .reset_index()
            if not maturity_schedule.empty
            else pd.DataFrame({"日期": pd.date_range(start=start, end=end, freq="D")})
        )
        daily_table = daily_table.merge(maturity_daily, on="日期", how="left")
        for action in ("被动买入", "主动买入", "卖出"):
            if action not in daily_table:
                daily_table[action] = 0.0
            daily_table[action] = daily_table[action].fillna(0.0)
        maturity_columns = [
            column
            for column in daily_table.columns
            if isinstance(column, str) and "/" in column
        ]
        for column in maturity_columns:
            daily_table[column] = daily_table[column].fillna(0.0)
        daily_table["自然到期合计"] = (
            daily_table[maturity_columns].sum(axis=1)
            if maturity_columns
            else 0.0
        )
        daily_table["卖出（正数列示）"] = -daily_table["卖出"]
        daily_table["买入合计"] = (
            daily_table["被动买入"] + daily_table["主动买入"]
        )
        daily_table["净买入"] = (
            daily_table["买入合计"] - daily_table["卖出（正数列示）"]
        )
        daily_table["日期"] = daily_table["日期"].dt.strftime(DATE_DISPLAY_FORMAT)
        daily_display_columns = [
            "日期",
            "被动买入",
            "主动买入",
            "买入合计",
            "卖出（正数列示）",
            "自然到期合计",
            "净买入",
        ] + maturity_columns
        st.dataframe(
            daily_table[daily_display_columns].rename(
                columns={
                    "被动买入": "被动买入（亿元）",
                    "主动买入": "主动买入（亿元）",
                    "买入合计": "买入合计（亿元）",
                    "卖出（正数列示）": "卖出合计（亿元）",
                    "自然到期合计": "自然到期合计（亿元）",
                    "净买入": "净买入（亿元）",
                }
            ),
            width="stretch",
            hide_index=True,
            height=420,
        )
        with st.expander("查看每日产品与期限明细"):
            op_filtered = op_filtered.copy()
            op_filtered["日期"] = op_filtered["日期"].dt.strftime(
                DATE_DISPLAY_FORMAT
            )
            detail_columns = [
                column
                for column in [
                    "日期",
                    "操作类型",
                    "来源",
                    "票据类型",
                    "实际结清期限",
                    "科目编码",
                    "金额（亿元）",
                ]
                if column in op_filtered
            ]
            st.dataframe(
                op_filtered[detail_columns]
                .sort_values(["日期", "操作类型"])
                .head(2000),
                width="stretch",
                hide_index=True,
            )
            st.caption("页面展示前2,000行；完整标准答案保留在SQLite。")

        st.subheader("预案一致性校验")
        plan_dates_for_check = (
            sorted(planned_operations["决策日"].unique())
            if not planned_operations.empty
            else []
        )
        if len(plan_dates_for_check) < 2:
            st.info(
                "至少需要两个已保存的单日未来预案，才能比较 T+0 预案尾部与 T+k 重算预案。"
                "这用于检验：没有新增真实信息时，滚动重算是否保持动态一致。"
            )
        else:
            p1, p2 = st.columns(2)
            base_decision = p1.selectbox(
                "T+0基准预案日",
                plan_dates_for_check[:-1],
                key="base_plan_consistency",
            )
            rerun_choices = [
                value for value in plan_dates_for_check if value > base_decision
            ]
            rerun_decision = p2.selectbox(
                "T+k重算预案日",
                rerun_choices,
                key="rerun_plan_consistency",
            )
            consistency = compare_plan_consistency(
                base_decision,
                rerun_decision,
            )
            if consistency.empty:
                st.info("当前两个预案没有可比较的重叠未来区间。")
            else:
                inconsistent = consistency[
                    consistency["状态"] == "不一致"
                ].copy()
                total_abs = float(inconsistent["差异（亿元）"].abs().sum())
                c_a, c_b = st.columns(2)
                c_a.metric("不一致分组数", f"{len(inconsistent):,}")
                c_b.metric("绝对差异合计（亿元）", f"{total_abs:,.4f}")
                st.dataframe(
                    consistency.sort_values(
                        "差异（亿元）",
                        key=lambda series: series.abs(),
                        ascending=False,
                    ).head(200),
                    width="stretch",
                    hide_index=True,
                )

        with st.expander("操作口径说明", expanded=False):
            st.dataframe(
                pd.DataFrame(
                    [{"操作类型": key, "口径": value} for key, value in ACTION_DETAIL.items()]
                ),
                width="stretch",
                hide_index=True,
            )

        st.subheader("每日操作汇总")
        if op_filtered.empty:
            st.info("所选区间没有操作。")
        else:
            st.dataframe(
                op_filtered.sort_values(["日期", "操作类型"])
                .head(2000)[
                    [
                        column
                        for column in [
                            "日期",
                            "操作类型",
                            "实际结清期限",
                            "票据类型",
                            "来源",
                            "科目编码",
                            "绝对金额（亿元）",
                        ]
                        if column in op_filtered
                    ]
                ],
                width="stretch",
                hide_index=True,
            )
            st.caption("页面展示前2,000行；完整标准答案保留在SQLite。")

        st.subheader("交易明细")
        if trades.empty:
            st.info("暂无逐笔交易流水。")
            filtered = pd.DataFrame()
        else:
            t1, t2 = st.columns(2)
            selected_trade_types = t1.multiselect(
                "交易流水类型",
                ["买入", "卖出"],
                default=["买入", "卖出"],
                key="strategy_trade_type_filter",
            )
            type_filter = t2.multiselect(
                "票据类型",
                sorted(trades["票据类型"].unique()),
                default=sorted(trades["票据类型"].unique()),
                key="strategy_trade_bill_type_filter",
            )
            filtered = trades[
                (trades["decision_date"].dt.date >= start)
                & (trades["decision_date"].dt.date <= end)
                & (trades["交易类型"].isin(selected_trade_types))
                & (trades["票据类型"].isin(type_filter))
            ].copy()
            st.dataframe(
                filtered[
                    [
                        "decision_date",
                        "bill_id",
                        "交易类型",
                        "来源",
                        "票据类型",
                        "project_code",
                        "金额（亿元）",
                        "市场利率（%）",
                        "realized_pnl",
                    ]
                ].rename(
                    columns={
                        "decision_date": "决策日期",
                        "bill_id": "票据ID",
                        "project_code": "科目编码",
                        "realized_pnl": "已实现非息收入（元）",
                    }
                ),
                width="stretch",
                hide_index=True,
            )

        st.subheader("实际收益情况")
        st.markdown(
            '<div class="section-note">按逐票账本独立重算利息收入、非息收入、资金收益、负债成本和浮盈变化。</div>',
            unsafe_allow_html=True,
        )
        if st.button("重算实际收益"):
            try:
                replay = replay_return(start, end)
                r1, r2, r3, r4, r5 = st.columns(5)
                r1.metric("利息收入（万元）", f"{replay.interest_income/1e4:,.2f}")
                r2.metric(
                    "非息收入（万元）",
                    f"{replay.non_interest_income/1e4:,.2f}",
                )
                r3.metric("资金收益（万元）", f"{replay.funding_income/1e4:,.2f}")
                r4.metric("负债成本（万元）", f"{replay.funding_cost/1e4:,.2f}")
                r5.metric("综合收益（万元）", f"{replay.total_return/1e4:,.2f}")
                st.write(
                    "约束校验：",
                    "全部通过" if replay.all_constraints_pass else "存在未通过项",
                )
            except Exception as exc:
                st.error(f"收益重算失败：{exc}")

        if not trades.empty and not filtered.empty:
            st.download_button(
                "下载交易 CSV",
                filtered.to_csv(index=False).encode("utf-8-sig"),
                "trades.csv",
                "text/csv",
            )


if page == "经营总览":
    st.title("经营总览")
    st.markdown(
        '<div class="section-note">先判断当前底盘、最近一次跑批和约束状态，再决定是否下钻策略。</div>',
        unsafe_allow_html=True,
    )
    overview_config = load_config()
    observation_date = st.date_input(
        "观察日",
        value=overview_config.start_date,
        key="overview_observation_date",
    )
    evaluation_end = overview_config.evaluation_end or date(2025, 6, 30)
    holding = query(
        """
        WITH sold AS (
            SELECT bill_id, SUM(amount_cents) AS sold_cents
            FROM trades
            WHERE trade_type='sell' AND decision_date <= ?
            GROUP BY bill_id
        ),
        exposure AS (
            SELECT b.is_key_sector,
                   b.face_value_cents - COALESCE(s.sold_cents,0) AS amount_cents
            FROM bills b
            LEFT JOIN sold s ON s.bill_id=b.id
            WHERE b.buy_date <= ?
              AND b.adjusted_maturity_date > ?
        )
        SELECT COUNT(*) AS bill_count,
               COALESCE(SUM(amount_cents),0)/100.0 AS amount,
               COALESCE(SUM(CASE WHEN is_key_sector=1
                   THEN amount_cents ELSE 0 END),0)/100.0 AS key_amount
        FROM exposure WHERE amount_cents > 0
        """,
        (
            observation_date.isoformat(),
            observation_date.isoformat(),
            observation_date.isoformat(),
        ),
    )
    future_passive = query(
        """
        SELECT COALESCE(SUM(face_value_cents),0)/100.0 AS amount
        FROM bills
        WHERE project_code <> 12601
          AND buy_date > ?
          AND buy_date <= ?
        """,
        (observation_date.isoformat(), evaluation_end.isoformat()),
    )
    latest = query(
        """
        SELECT * FROM simulation_daily
        ORDER BY simulation_date DESC LIMIT 1
        """
    )
    diagnostics = query(
        "SELECT COUNT(*) AS count FROM solver_diagnostics"
    )
    amount = float(holding.iloc[0]["amount"]) if not holding.empty else 0.0
    key_amount = (
        float(holding.iloc[0]["key_amount"]) if not holding.empty else 0.0
    )
    bill_count = (
        int(holding.iloc[0]["bill_count"]) if not holding.empty else 0
    )
    passive_amount = (
        float(future_passive.iloc[0]["amount"])
        if not future_passive.empty
        else 0.0
    )
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric(
        f"{observation_date:%y/%m/%d} 持仓（亿元）",
        f"{amount / YUAN_PER_YI:,.2f}",
    )
    m2.metric("时点持仓票据（张）", f"{bill_count:,}")
    m3.metric("重点领域（亿元）", f"{key_amount / YUAN_PER_YI:,.2f}")
    m4.metric(
        f"至 {evaluation_end:%y/%m/%d} 被动流入（亿元）",
        f"{passive_amount / YUAN_PER_YI:,.2f}",
    )
    m5.metric(
        "最近跑批状态",
        (
            "成功"
            if not latest.empty and int(latest.iloc[0]["solver_success"])
            else ("失败" if not latest.empty else "未跑批")
        ),
    )
    diagnostic_count = (
        int(diagnostics.iloc[0]["count"]) if not diagnostics.empty else 0
    )
    if diagnostic_count:
        st.warning(f"当前有 {diagnostic_count} 项最小松弛或应急调仓诊断待处理。")
    if latest.empty:
        st.info("尚无跑批结果。请先到“场景配置与跑批”完成参数检查并启动。")
    else:
        st.caption(
            f"最近运行日：{latest.iloc[0]['simulation_date']}｜"
            f"求解信息：{latest.iloc[0]['solver_message']}"
        )
        operations_for_overview = load_strategy_operations()
        planned_for_overview = load_planned_operations()
        if (
            not planned_for_overview.empty
            and (
                operations_for_overview.empty
                or operations_for_overview["日期"].dt.date.nunique() <= 1
            )
        ):
            first_plan = sorted(planned_for_overview["决策日"].unique())[0]
            operations_for_overview = planned_for_overview[
                planned_for_overview["决策日"] == first_plan
            ].copy()
            overview_caption = (
                f"当前实际滚动执行只有 1 天，已切换为 {first_plan} 单日未来预案的逐日路径。"
            )
        else:
            overview_caption = "买入为正、卖出为负；期限与类型请到未来最优策略下钻。"
        st.subheader("逐日策略总览")
        if operations_for_overview.empty:
            st.info("暂无逐日策略数据。")
        else:
            timeline = operations_for_overview.pivot_table(
                index="日期",
                columns="操作类型",
                values="金额（亿元）",
                aggfunc="sum",
                fill_value=0.0,
            )
            for column in ("被动买入", "主动买入", "卖出"):
                if column not in timeline:
                    timeline[column] = 0.0
            st.bar_chart(timeline[["被动买入", "主动买入", "卖出"]])
            st.caption(overview_caption)


if page == "约束与应急":
    st.title("约束与应急")
    st.markdown(
        '<div class="section-note">正式模型不自动放松硬约束；不可行时另跑最小松弛诊断，应急方案等待人工审批。</div>',
        unsafe_allow_html=True,
    )
    config = load_config()
    rows = [
        {"约束": "C1 总规模", "配置": f"{config.total_scale / YUAN_PER_YI:,.2f} 亿元", "状态": "启用"},
        {"约束": "C2 月末余额", "配置": f"{len(config.month_end_balance_schedule)} 个月", "状态": "逐月配置"},
        {"约束": "C3 表内RWA", "配置": "—" if config.on_balance_rwa_limit is None else f"{config.on_balance_rwa_limit / YUAN_PER_YI:,.2f} 亿元", "状态": "关闭" if config.on_balance_rwa_limit is None else "启用"},
        {"约束": "C4 表外RWA", "配置": "—" if config.off_balance_rwa_limit is None else f"{config.off_balance_rwa_limit / YUAN_PER_YI:,.2f} 亿元", "状态": "关闭" if config.off_balance_rwa_limit is None else "启用"},
        {"约束": "C3+C4 表内外RWA总额", "配置": "—" if config.total_rwa_limit is None else f"{config.total_rwa_limit / YUAN_PER_YI:,.2f} 亿元", "状态": "关闭" if config.total_rwa_limit is None else "启用"},
        {"约束": "C5 日买入限额", "配置": f"{config.daily_buy_limit / YUAN_PER_YI:,.2f} 亿元", "状态": "启用"},
        {"约束": "C6 全口径日卖出限额", "配置": f"{config.daily_sell_limit / YUAN_PER_YI:,.2f} 亿元", "状态": "启用"},
        {"约束": "C7 重点领域", "配置": "—" if config.key_sector_minimum is None else f"{config.key_sector_minimum / YUAN_PER_YI:,.2f} 亿元", "状态": "关闭" if config.key_sector_minimum is None else "启用"},
        {"约束": "C8 卖出≤可用持仓", "配置": "含当日流入/买入", "状态": "始终启用"},
        {"约束": "C9 12602被动买入", "配置": "可卖、不可主动买", "状态": "始终启用"},
    ]
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    margins = load_constraint_margins()
    st.subheader("逐日约束余量")
    if margins.empty:
        st.info("暂无已保存的 LP 约束余量。完成一次新版跑批后会在这里展示 C1—C8 的余量和影子价格；C9 由变量边界保证。")
    else:
        selected_decision = st.selectbox(
            "选择决策日",
            sorted(margins["决策日"].unique()),
            key="constraint_margin_decision",
        )
        margin_view = margins[margins["决策日"] == selected_decision].copy()
        constraints_selected = st.multiselect(
            "约束类型",
            sorted(margin_view["约束"].unique()),
            default=sorted(margin_view["约束"].unique()),
        )
        margin_view = margin_view[margin_view["约束"].isin(constraints_selected)]
        st.dataframe(
            margin_view.sort_values("余量（亿元）").head(200),
            width="stretch",
            hide_index=True,
        )
        tight_count = int((margin_view["状态"] == "绑定/紧约束").sum())
        st.caption(
            f"绑定/紧约束 {tight_count} 条。C9 不以余量形式展示，因 12602 主动买入变量从源头不存在。"
        )
    diagnostic = query(
        """
        SELECT decision_date, item_type, item_key,
               amount_cents/10000000000.0 AS amount_yi
        FROM solver_diagnostics
        ORDER BY decision_date, item_type, item_key
        """
    )
    st.subheader("最小松弛与应急调仓")
    if diagnostic.empty:
        st.success("当前没有已记录的最小松弛或应急调仓项目。")
    else:
        diagnostic["项目类型"] = diagnostic["item_type"].map(
            {
                "relaxation": "最小松弛",
                "emergency_buy": "应急买入",
                "emergency_sell": "应急卖出",
            }
        )
        st.warning("以下仅为诊断建议，尚未获得人工审批，不会自动执行。")
        st.dataframe(
            diagnostic.rename(
                columns={
                    "decision_date": "决策日",
                    "item_key": "约束/分组",
                    "amount_yi": "金额（亿元）",
                }
            )[["决策日", "项目类型", "约束/分组", "金额（亿元）"]],
            width="stretch",
            hide_index=True,
        )


if page == "收益与归因":
    st.title("收益与归因")
    st.markdown(
        '<div class="section-note">按逐票账本独立重算五类收益；综合收益与已实现非息收入分开展示。</div>',
        unsafe_allow_html=True,
    )
    config = load_config()
    r1, r2 = st.columns(2)
    return_start = r1.date_input("收益起始日", value=config.start_date)
    return_end = r2.date_input(
        "收益截止日",
        value=config.evaluation_end or date(2025, 6, 30),
    )
    realized = query(
        """
        SELECT decision_date,
               COALESCE(SUM(realized_pnl_cents),0)/100.0 AS realized_pnl
        FROM trades WHERE trade_type='sell'
        GROUP BY decision_date ORDER BY decision_date
        """
    )
    if not realized.empty:
        realized["日期"] = pd.to_datetime(realized["decision_date"])
        realized = realized[
            (realized["日期"].dt.date >= return_start)
            & (realized["日期"].dt.date <= return_end)
        ]
        realized["累计非息收入（万元）"] = (
            realized["realized_pnl"].cumsum() / 10_000
        )
        st.line_chart(realized.set_index("日期")[["累计非息收入（万元）"]])
    if st.button("独立重算全部收益", type="primary"):
        try:
            replay = replay_return(return_start, return_end)
            values = pd.DataFrame(
                {
                    "收益项目": [
                        "利息收入",
                        "非息收入",
                        "资金收益",
                        "负债成本（减项）",
                        "浮盈变化",
                    ],
                    "金额（万元）": [
                        replay.interest_income / 1e4,
                        replay.non_interest_income / 1e4,
                        replay.funding_income / 1e4,
                        -replay.funding_cost / 1e4,
                        (
                            replay.total_return
                            - replay.interest_income
                            - replay.non_interest_income
                            - replay.funding_income
                            + replay.funding_cost
                        )
                        / 1e4,
                    ],
                }
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("综合收益（万元）", f"{replay.total_return / 1e4:,.2f}")
            m2.metric("非息收入（万元）", f"{replay.non_interest_income / 1e4:,.2f}")
            m3.metric("约束复核", "通过" if replay.all_constraints_pass else "未通过")
            st.bar_chart(values.set_index("收益项目"))
            st.dataframe(values, width="stretch", hide_index=True)
        except Exception as exc:
            st.error(f"收益重算失败：{exc}")


if page == "执行与审计":
    st.title("执行与审计")
    st.markdown(
        '<div class="section-note">查看逐笔买卖、生命周期事件和数据质量记录，并导出给执行与复核人员。</div>',
        unsafe_allow_html=True,
    )
    audit_trades = load_trades()
    events = query(
        """
        SELECT event_date, bill_id, event_type,
               amount_cents/10000000000.0 AS amount_yi, trade_id, created_at
        FROM bill_events ORDER BY event_date, id
        """
    )
    quarantine = query(
        """
        SELECT source_file, source_sheet, source_row,
               error_code, error_message, created_at
        FROM quarantine ORDER BY id DESC
        """
    )
    a1, a2, a3 = st.columns(3)
    a1.metric("交易流水（笔）", len(audit_trades))
    a2.metric("生命周期事件（条）", len(events))
    a3.metric("隔离数据（条）", len(quarantine))
    st.subheader("交易流水")
    if audit_trades.empty:
        st.info("暂无交易流水。")
    else:
        st.dataframe(audit_trades, width="stretch", hide_index=True)
        st.download_button(
            "下载交易流水 CSV",
            audit_trades.to_csv(index=False).encode("utf-8-sig"),
            "交易流水.csv",
            "text/csv",
        )
    st.subheader("票据生命周期")
    if events.empty:
        st.info("暂无生命周期事件。")
    else:
        st.dataframe(events, width="stretch", hide_index=True)
    with st.expander("数据质量隔离区"):
        if quarantine.empty:
            st.success("当前没有隔离数据。")
        else:
            st.dataframe(quarantine, width="stretch", hide_index=True)


if page == "未来最优策略":
    render_actual_scale_comparison()
