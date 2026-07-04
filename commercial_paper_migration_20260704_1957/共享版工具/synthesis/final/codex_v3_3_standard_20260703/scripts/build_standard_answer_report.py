from __future__ import annotations

import csv
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from datetime import date as Date
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[2]
DB = Path(os.environ.get("BILL_STANDARD_ANSWER_DB", ROOT / "Codex工作区" / "output" / "v3_3_1231" / "strategy_1231_jan.sqlite"))
BASE_DB = Path(os.environ.get("BILL_DB_PATH", ROOT / "Codex工作区" / "output" / "v3_3_1231" / "strategy_1231.sqlite"))
OUT = Path(os.environ.get("BILL_STANDARD_ANSWER_OUT", ROOT / "Codex共享区" / "reports" / "standard_answer_180d"))
YUAN_PER_YI = 100_000_000.0
STANDARD_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(STANDARD_ROOT / "src"))
sys.path.insert(1, str(ROOT / "Codex工作区" / "src"))


SOURCE = {"direct": "直贴", "transfer": "转贴"}
TYPE = {"silver": "银行承兑汇票", "commercial": "商业承兑汇票"}
ACTION = {"buy": "主动买入", "sell": "卖出", "cash": "现金"}
PROJECT_CODE = {
    ("direct", "silver"): "12501/12505",
    ("direct", "commercial"): "12502/12506",
    ("transfer", "silver"): "12601",
    ("transfer", "commercial"): "12602",
}


def money_yi(cents: int | float) -> float:
    return float(cents) / 100.0 / YUAN_PER_YI


def md_table(headers: list[str], rows: list[list[object]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        out.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(out)


def build_problem_snapshot(start: str, end: str) -> object | None:
    try:
        from bill_agent.application import BillAgentService
        from bill_agent.china_holidays import DEFAULT_CHINA_CALENDAR
        from bill_agent.config import build_constraint_schedule, load_runtime_config
        from bill_agent.db import BillDatabase
        from bill_agent.rates import RateRepository
    except Exception as error:
        raise RuntimeError(f"报告快照依赖加载失败: {error}") from error

    start_date = Date.fromisoformat(start)
    end_date = Date.fromisoformat(end)
    database = BillDatabase(BASE_DB)
    config = load_runtime_config(database)
    accounting_start = start_date + timedelta(days=1)
    constraints = build_constraint_schedule(
        config,
        accounting_start,
        evaluation_end=end_date,
    )
    return BillAgentService(
        database,
        DEFAULT_CHINA_CALENDAR,
        rate_repository=RateRepository(database),
    ).build_problem_from_baseline(
        start_date,
        (end_date - accounting_start).days + 1,
        constraints,
    )


def tenor_between(plan_date: str, maturity_date: str) -> str:
    try:
        p = datetime.fromisoformat(plan_date)
        m = datetime.fromisoformat(maturity_date)
    except ValueError:
        return ""
    gap = max(0, min(6, (m.year - p.year) * 12 + m.month - p.month))
    return "ON" if gap == 0 else f"{gap}M"


def product_of(group: object) -> tuple[str, str, str, str]:
    source_obj = getattr(group, "source")
    bill_type_obj = getattr(group, "bill_type")
    source = getattr(source_obj, "value", source_obj)
    bill_type = getattr(bill_type_obj, "value", bill_type_obj)
    source_label = SOURCE.get(source, source)
    type_label = TYPE.get(bill_type, bill_type)
    return source_label, type_label, f"{source_label}·{type_label}", PROJECT_CODE.get((source, bill_type), "")


def market_rate_for(problem: object | None, day: str, group: object) -> float:
    if problem is None:
        return 0.0
    current = Date.fromisoformat(day)
    tenor = tenor_between(day, group.maturity_date.isoformat())
    rate = float(problem.market_rates.get((current, tenor), 0.0))
    bill_type_obj = getattr(group, "bill_type")
    bill_type = getattr(bill_type_obj, "value", bill_type_obj)
    return rate + 0.0020 if bill_type == "commercial" else rate


def portfolio_unrealized(
    holdings: dict[str, float],
    day: str,
    group_map: dict[str, object],
    problem: object | None,
) -> float:
    current = Date.fromisoformat(day)
    total = 0.0
    for group_id, amount in holdings.items():
        group = group_map[group_id]
        remaining_days = max(0, (group.maturity_date - current).days)
        total += amount * (group.buy_rate - market_rate_for(problem, day, group)) * remaining_days / 360.0
    return total


def add_weighted(bucket: dict[tuple[str, ...], list[float]], key: tuple[str, ...], amount: float, rate: float) -> None:
    row = bucket.setdefault(key, [0.0, 0.0])
    row[0] += amount
    row[1] += amount * rate


def weighted_rate(row: list[float]) -> str:
    return f"{row[1] / row[0] * 100:.2f}" if row and row[0] else ""


def split_item(
    operation_type: str,
    item_key: str,
    plan_date: str,
    group_map: dict[str, object],
) -> dict[str, str]:
    if operation_type == "buy":
        parts = item_key.split("|")
        if len(parts) >= 3 and parts[0] == "ACTIVE":
            return {
                "来源": "转贴",
                "票据类型": "银行承兑汇票",
                "期限": parts[2],
                "科目编码": "12601",
                "到期日": "",
                "买入利率（%）": "",
                "分组": item_key,
            }
    parts = item_key.split("|")
    if len(parts) >= 6 and parts[0] in SOURCE:
        maturity = parts[3]
        return {
            "来源": SOURCE.get(parts[0], parts[0]),
            "票据类型": TYPE.get(parts[1], parts[1]),
            "期限": tenor_between(plan_date, maturity),
            "科目编码": "",
            "到期日": maturity,
            "买入利率（%）": f"{float(parts[2]) * 100:.2f}" if parts[2] else "",
            "分组": item_key,
        }
    group = group_map.get(item_key)
    if group is not None:
        source = getattr(group, "source").value
        bill_type = getattr(group, "bill_type").value
        maturity = getattr(group, "maturity_date").isoformat()
        return {
            "来源": SOURCE.get(source, source),
            "票据类型": TYPE.get(bill_type, bill_type),
            "期限": tenor_between(plan_date, maturity),
            "科目编码": PROJECT_CODE.get((source, bill_type), ""),
            "到期日": maturity,
            "买入利率（%）": f"{float(getattr(group, 'buy_rate')) * 100:.2f}",
            "分组": item_key,
        }
    return {
        "来源": "同质组ID",
        "票据类型": "未解析",
        "期限": "",
        "科目编码": "",
        "到期日": "",
        "买入利率（%）": "",
        "分组": item_key,
    }


def fetchall(con: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return list(con.execute(sql, params))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    answer = con.execute(
        """
        SELECT decision_date, evaluation_end, solver, solver_status, objective,
               total_buy_cents, total_sell_cents, terminal_cash_cents,
               group_count, buy_family_count, variable_count, equality_count,
               inequality_count, nonzero_count, solve_seconds, total_seconds, created_at
        FROM standard_answer_runs
        ORDER BY created_at DESC
        LIMIT 1
        """
    ).fetchone()
    if answer is None:
        raise SystemExit("standard_answer_runs is empty")
    decision = answer["decision_date"]
    problem = build_problem_snapshot(decision, answer["evaluation_end"])
    group_map = {group.group_id: group for group in problem.groups} if problem else {}
    family_map = {family.family_id: family for family in problem.buy_families} if problem else {}

    ops = fetchall(
        con,
        """
        SELECT plan_date, operation_type, item_key, amount_cents
        FROM planned_operations
        WHERE decision_date=?
        ORDER BY plan_date, operation_type, item_key
        """,
        (decision,),
    )
    enriched = []
    for row in ops:
        tags = split_item(
            row["operation_type"],
            row["item_key"],
            row["plan_date"],
            group_map,
        )
        amount_yi = money_yi(row["amount_cents"])
        enriched.append(
            {
                "日期": row["plan_date"],
                "操作": ACTION.get(row["operation_type"], row["operation_type"]),
                "金额（亿元）": amount_yi,
                **tags,
            }
        )

    daily: dict[str, dict[str, float]] = {}
    product_totals: dict[tuple[str, str, str], float] = {}
    tenor_totals: dict[tuple[str, str], float] = {}
    rate_rows: dict[tuple[str, str, str], list[float]] = {}
    monthly: dict[tuple[str, str], float] = {}
    buy_by_day_family: dict[tuple[str, str], float] = defaultdict(float)
    sell_by_day_group: dict[tuple[str, str], float] = defaultdict(float)
    cash_by_day: dict[str, float] = {}
    for row in enriched:
        day = daily.setdefault(row["日期"], {"主动买入": 0.0, "卖出": 0.0, "现金": 0.0})
        day[row["操作"]] = day.get(row["操作"], 0.0) + row["金额（亿元）"]
        if row["操作"] == "现金":
            cash_by_day[row["日期"]] = row["金额（亿元）"] * YUAN_PER_YI
        month = row["日期"][:7]
        monthly[(month, row["操作"])] = monthly.get((month, row["操作"]), 0.0) + row["金额（亿元）"]
        if row["操作"] == "主动买入":
            buy_by_day_family[(row["日期"], row["分组"])] += row["金额（亿元）"] * YUAN_PER_YI
        if row["操作"] == "卖出":
            sell_by_day_group[(row["日期"], row["分组"])] += row["金额（亿元）"] * YUAN_PER_YI
        if row["操作"] in {"主动买入", "卖出"}:
            product_totals[(row["操作"], row["来源"], row["票据类型"])] = product_totals.get((row["操作"], row["来源"], row["票据类型"]), 0.0) + row["金额（亿元）"]
            tenor_totals[(row["操作"], row["期限"] or "未解析")] = tenor_totals.get((row["操作"], row["期限"] or "未解析"), 0.0) + row["金额（亿元）"]
            if row["买入利率（%）"]:
                key = (row["操作"], row["来源"], row["票据类型"])
                rate_rows.setdefault(key, [0.0, 0.0])
                rate_rows[key][0] += row["金额（亿元）"] * float(row["买入利率（%）"])
                rate_rows[key][1] += row["金额（亿元）"]

    passive_by_day_group: dict[tuple[str, str], float] = defaultdict(float)
    passive_direct_by_day: dict[str, float] = defaultdict(float)
    passive_transfer_commercial_by_day: dict[str, float] = defaultdict(float)
    if problem is not None:
        for (day, group_id), amount in problem.passive_inflows.items():
            group = group_map[group_id]
            day_key = day.isoformat()
            passive_by_day_group[(day_key, group_id)] += amount
            if group.source.value == "direct":
                passive_direct_by_day[day_key] += amount
            elif group.source.value == "transfer" and group.bill_type.value == "commercial":
                passive_transfer_commercial_by_day[day_key] += amount

    holdings = {
        group_id: group.initial_holding
        for group_id, group in group_map.items()
        if group.initial_holding > 0
    }
    daily_rows = []
    income_rows = []
    flow_rows = []
    balance_rows = []
    cumulative_bill_interest_income = 0.0
    cumulative_cash_interest_income = 0.0
    cumulative_bill_interest_expense = 0.0
    cumulative_cash_interest_expense = 0.0
    cumulative_non_interest = 0.0
    cumulative_unrealized_change = 0.0
    dates = [day.isoformat() for day in problem.dates] if problem else sorted(daily)
    previous_unrealized = (
        portfolio_unrealized(holdings, dates[0], group_map, problem)
        if dates
        else 0.0
    )
    opening_unrealized = previous_unrealized
    for day in dates:
        active_buy = daily.get(day, {}).get("主动买入", 0.0) * YUAN_PER_YI
        transfer_sell = daily.get(day, {}).get("卖出", 0.0) * YUAN_PER_YI
        cash = cash_by_day.get(day, 0.0)
        inflows: dict[str, float] = defaultdict(float)
        flow_buckets: dict[tuple[str, str, str, str], dict[str, list[float]]] = {}
        for (buy_day, family_id), amount in buy_by_day_family.items():
            if buy_day != day or family_id not in family_map:
                continue
            for group_id, fraction in family_map[family_id].allocations.items():
                allocated = amount * fraction
                inflows[group_id] += allocated
                group = group_map[group_id]
                source_label, type_label, product, _ = product_of(group)
                tenor = tenor_between(day, group.maturity_date.isoformat())
                bucket = flow_buckets.setdefault((source_label, type_label, product, tenor), {})
                add_weighted(bucket, "发生", allocated, group.buy_rate)
        for (flow_day, group_id), amount in passive_by_day_group.items():
            if flow_day == day:
                inflows[group_id] += amount
                group = group_map[group_id]
                source_label, type_label, product, _ = product_of(group)
                tenor = tenor_between(day, group.maturity_date.isoformat())
                bucket = flow_buckets.setdefault((source_label, type_label, product, tenor), {})
                add_weighted(bucket, "发生", amount, group.buy_rate)

        today = Date.fromisoformat(day)
        for group_id, amount in list(holdings.items()):
            group = group_map[group_id]
            if group.maturity_date == today:
                source_label, type_label, product, _ = product_of(group)
                bucket = flow_buckets.setdefault((source_label, type_label, product, "ON"), {})
                add_weighted(bucket, "到期", amount, group.buy_rate)

        day_non_interest = 0.0
        for (sell_day, group_id), amount in sell_by_day_group.items():
            if sell_day != day:
                continue
            group = group_map.get(group_id)
            if group is None:
                continue
            tenor_key = tenor_between(day, group.maturity_date.isoformat())
            market = market_rate_for(problem, day, group)
            day_non_interest += (
                amount
                * (group.buy_rate - market)
                * max(0, (group.maturity_date - Date.fromisoformat(day)).days)
                / 360.0
            )
            source_label, type_label, product, _ = product_of(group)
            bucket = flow_buckets.setdefault((source_label, type_label, product, tenor_key), {})
            add_weighted(bucket, "卖出", amount, group.buy_rate)
            add_weighted(bucket, "卖出市场", amount, float(market))

        new_holdings: dict[str, float] = {}
        for group_id, group in group_map.items():
            if group.maturity_date <= today:
                continue
            amount = holdings.get(group_id, 0.0) + inflows.get(group_id, 0.0)
            amount -= sell_by_day_group.get((day, group_id), 0.0)
            if amount > 0.005:
                new_holdings[group_id] = amount
        holdings = new_holdings
        day_bill_interest_income = sum(
            amount * group_map[group_id].buy_rate / 360.0
            for group_id, amount in holdings.items()
        )
        dr001 = float(problem.dr001.get(today, 0.0)) if problem else 0.0
        balance = sum(holdings.values())
        day_cash_interest_income = cash * dr001 / 360.0
        day_bill_interest_expense = balance * dr001 / 360.0
        day_cash_interest_expense = cash * dr001 / 360.0
        current_unrealized = portfolio_unrealized(holdings, day, group_map, problem)
        day_unrealized_change = current_unrealized - previous_unrealized
        previous_unrealized = current_unrealized
        cumulative_bill_interest_income += day_bill_interest_income
        cumulative_cash_interest_income += day_cash_interest_income
        cumulative_bill_interest_expense += day_bill_interest_expense
        cumulative_cash_interest_expense += day_cash_interest_expense
        cumulative_non_interest += day_non_interest
        cumulative_unrealized_change += day_unrealized_change
        passive_direct = passive_direct_by_day.get(day, 0.0)
        passive_transfer_commercial = passive_transfer_commercial_by_day.get(day, 0.0)
        for (source_label, type_label, product, tenor), bucket in sorted(flow_buckets.items()):
            flow_rows.append([
                day,
                source_label,
                type_label,
                product,
                tenor,
                f"{bucket.get('发生', [0.0, 0.0])[0] / YUAN_PER_YI:,.2f}",
                weighted_rate(bucket.get("发生", [])),
                f"{bucket.get('到期', [0.0, 0.0])[0] / YUAN_PER_YI:,.2f}",
                weighted_rate(bucket.get("到期", [])),
                f"{bucket.get('卖出', [0.0, 0.0])[0] / YUAN_PER_YI:,.2f}",
                weighted_rate(bucket.get("卖出", [])),
                weighted_rate(bucket.get("卖出市场", [])),
            ])
        balance_buckets: dict[tuple[str, str, str, str], list[float]] = {}
        for group_id, amount in holdings.items():
            group = group_map[group_id]
            source_label, type_label, product, _ = product_of(group)
            tenor = tenor_between(day, group.maturity_date.isoformat())
            add_weighted(balance_buckets, (source_label, type_label, product, tenor), amount, group.buy_rate)
        for (source_label, type_label, product, tenor), row in sorted(balance_buckets.items()):
            balance_rows.append([
                day,
                source_label,
                type_label,
                product,
                tenor,
                f"{row[0] / YUAN_PER_YI:,.2f}",
                weighted_rate(row),
            ])
        daily_rows.append(
            [
                day,
                f"{active_buy / YUAN_PER_YI:,.2f}",
                f"{passive_direct / YUAN_PER_YI:,.2f}",
                f"{passive_transfer_commercial / YUAN_PER_YI:,.2f}",
                f"{transfer_sell / YUAN_PER_YI:,.2f}",
                f"{balance / YUAN_PER_YI:,.2f}",
                f"{day_bill_interest_income / 10_000:,.2f}",
                f"{day_cash_interest_income / 10_000:,.2f}",
                f"{day_bill_interest_expense / 10_000:,.2f}",
                f"{day_cash_interest_expense / 10_000:,.2f}",
                f"{day_non_interest / 10_000:,.2f}",
                f"{day_unrealized_change / 10_000:,.2f}",
                f"{cumulative_bill_interest_income / 10_000:,.2f}",
                f"{cumulative_cash_interest_income / 10_000:,.2f}",
                f"{cumulative_bill_interest_expense / 10_000:,.2f}",
                f"{cumulative_cash_interest_expense / 10_000:,.2f}",
                f"{cumulative_non_interest / 10_000:,.2f}",
                f"{cumulative_unrealized_change / 10_000:,.2f}",
            ]
        )
        income_rows.append(daily_rows[-1])

    ending_unrealized = previous_unrealized
    business_comprehensive_return = (
        cumulative_bill_interest_income
        + cumulative_cash_interest_income
        - cumulative_bill_interest_expense
        - cumulative_cash_interest_expense
        + cumulative_non_interest
        + cumulative_unrealized_change
    )
    optimizer_objective = float(answer["objective"])
    objective_gap = business_comprehensive_return - optimizer_objective

    month_rows = []
    for month in sorted({key[0] for key in monthly}):
        buy = monthly.get((month, "主动买入"), 0.0)
        sell = monthly.get((month, "卖出"), 0.0)
        cash = monthly.get((month, "现金"), 0.0)
        month_rows.append([month, f"{buy:,.2f}", f"{sell:,.2f}", f"{buy - sell:,.2f}", f"{cash:,.2f}"])

    product_rows = [
        [
            op,
            source,
            bill_type,
            f"{amount:,.2f}",
            (
                f"{rate_rows[(op, source, bill_type)][0] / rate_rows[(op, source, bill_type)][1]:.2f}"
                if (op, source, bill_type) in rate_rows
                and rate_rows[(op, source, bill_type)][1]
                else ""
            ),
        ]
        for (op, source, bill_type), amount in sorted(product_totals.items(), key=lambda x: (x[0][0], -x[1]))
    ]
    tenor_rows = [
        [op, ten, f"{amount:,.2f}"]
        for (op, ten), amount in sorted(tenor_totals.items(), key=lambda x: (x[0][0], x[0][1]))
    ]

    csv_path = OUT / "180天满血标准答案_逐日操作明细.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=["日期", "操作", "来源", "票据类型", "期限", "科目编码", "到期日", "买入利率（%）", "金额（亿元）", "分组"])
        writer.writeheader()
        writer.writerows(enriched)

    daily_csv = OUT / "180天满血标准答案_每日汇总.csv"
    with daily_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "日期",
            "主动买入（亿元）",
            "被动直贴（亿元）",
            "被动商票转贴（亿元）",
            "转贴卖出（亿元）",
            "票据余额（亿元）",
            "当日票据利息收入（万元）",
            "当日现金利息收入（万元）",
            "当日票据利息支出（万元）",
            "当日现金利息支出（万元）",
            "当日非息净收入（万元）",
            "当日浮盈变化（万元）",
            "累计票据利息收入（万元）",
            "累计现金利息收入（万元）",
            "累计票据利息支出（万元）",
            "累计现金利息支出（万元）",
            "累计非息净收入（万元）",
            "累计浮盈变化（万元）",
        ])
        writer.writerows(daily_rows)
    flow_csv = OUT / "180天满血标准答案_每日产品期限流量.csv"
    with flow_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "日期",
            "来源",
            "票据类型",
            "产品",
            "期限",
            "发生金额（亿元）",
            "发生平均买入利率（%）",
            "到期金额（亿元）",
            "到期平均买入利率（%）",
            "卖出金额（亿元）",
            "卖出平均买入利率（%）",
            "卖出平均市场利率（%）",
        ])
        writer.writerows(flow_rows)
    balance_csv = OUT / "180天满血标准答案_每日产品期限余额.csv"
    with balance_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "日期",
            "来源",
            "票据类型",
            "产品",
            "期限",
            "余额（亿元）",
            "平均买入利率（%）",
        ])
        writer.writerows(balance_rows)

    report = f"""# 180天满血标准答案综合收益报告

## 1. 标准答案结论

本报告基于展示库 `{DB}` 中已固化的 MindOpt 180天满血 Optimal 解生成，未重新求解。

{md_table(
    ["项目", "数值"],
    [
        ["决策日", answer["decision_date"]],
        ["收益评价截止日", answer["evaluation_end"]],
        ["求解器", answer["solver"]],
        ["状态", answer["solver_status"]],
        ["业务综合收益（六项勾稽）", f'{business_comprehensive_return / YUAN_PER_YI:,.4f} 亿元'],
        ["LP优化目标值（剔除期初浮盈常数）", f'{optimizer_objective / YUAN_PER_YI:,.4f} 亿元'],
        ["期初浮盈", f'{opening_unrealized / YUAN_PER_YI:,.4f} 亿元'],
        ["期末浮盈", f'{ending_unrealized / YUAN_PER_YI:,.4f} 亿元'],
        ["浮盈变动（期末-期初）", f'{cumulative_unrealized_change / YUAN_PER_YI:,.4f} 亿元'],
        ["六项合计与LP目标差额", f'{objective_gap / YUAN_PER_YI:,.4f} 亿元'],
        ["累计主动买入", f'{money_yi(answer["total_buy_cents"]):,.2f} 亿元'],
        ["累计卖出", f'{money_yi(answer["total_sell_cents"]):,.2f} 亿元'],
        ["期末现金", f'{money_yi(answer["terminal_cash_cents"]):,.2f} 亿元'],
        ["端到端耗时", f'{answer["total_seconds"] / 60:,.2f} 分钟'],
    ],
)}

> 收益勾稽：业务综合收益 = 票据利息收入 + 票据非息净收入 - 票据利息支出 + 票据浮盈变动 + 现金利息收入 - 现金利息支出。
> LP优化目标值为了避免无关常数影响求解，剔除了期初浮盈常数；因此 `业务综合收益 = LP优化目标值 - 期初浮盈`。

## 2. 模型指纹

{md_table(
    ["指标", "数值"],
    [
        ["同质组数量", f'{answer["group_count"]:,}'],
        ["主动买入族数量", f'{answer["buy_family_count"]:,}'],
        ["变量数量", f'{answer["variable_count"]:,}'],
        ["等式约束", f'{answer["equality_count"]:,}'],
        ["不等式约束", f'{answer["inequality_count"]:,}'],
        ["非零系数", f'{answer["nonzero_count"]:,}'],
        ["求解耗时", f'{answer["solve_seconds"] / 60:,.2f} 分钟'],
    ],
)}

## 3. 月度买卖路径

{md_table(["月份", "主动买入（亿元）", "卖出（亿元）", "净买入（亿元）", "月末现金/当月现金记录合计（亿元）"], month_rows)}

## 4. 产品结构汇总

{md_table(["操作", "来源", "票据类型", "金额（亿元）", "加权买入利率（%）"], product_rows[:80])}

> 注：本报告通过重建LP输入还原卖出端同质组字典，不重新求解。若仍出现“同质组ID/未解析”，表示该分组ID未能在当前输入字典中匹配。

## 5. 期限结构汇总

{md_table(["操作", "期限", "金额（亿元）"], tenor_rows)}

## 6. 每日经营路径（全180天）

{md_table([
    "日期",
    "主动买入（亿元）",
    "被动直贴（亿元）",
    "被动商票转贴（亿元）",
    "转贴卖出（亿元）",
    "票据余额（亿元）",
    "当日票据利息收入（万元）",
    "当日现金利息收入（万元）",
    "当日票据利息支出（万元）",
    "当日现金利息支出（万元）",
    "当日非息净收入（万元）",
    "当日浮盈变化（万元）",
    "累计票据利息收入（万元）",
    "累计现金利息收入（万元）",
    "累计票据利息支出（万元）",
    "累计现金利息支出（万元）",
    "累计非息净收入（万元）",
    "累计浮盈变化（万元）",
], daily_rows)}

## 7. 附件

- `180天满血标准答案_每日汇总.csv`：每日总量、票据/现金利息收入、票据/现金利息支出、非息净收入、浮盈变化及累计值。
- `180天满血标准答案_每日产品期限流量.csv`：每日按产品×期限拆分的发生、到期、卖出量及平均利率。
- `180天满血标准答案_每日产品期限余额.csv`：每日按产品×期限拆分的余额及平均买入利率。
- `180天满血标准答案_逐日操作明细.csv`：完整逐日操作明细，共 {len(enriched):,} 行。

## 8. 当前口径说明

- 利率精度：整数 1bp，不做利率带降维。
- 到期与现金流：按实际结清日进入模型。
- 硬约束：正式模型不自动放松。
- 利息收入拆分为票据利息收入与现金利息收入；利息支出拆分为票据利息支出与现金利息支出。
- 当前非息净收入按已实现卖出价差收入列示；后续中收目标模块上线后再拆分考核中收、手续费等管理口径。
"""
    report_path = OUT / "180天满血标准答案综合收益报告.md"
    report_path.write_text(report, encoding="utf-8")
    print(report_path)
    print(daily_csv)
    print(flow_csv)
    print(balance_csv)
    print(csv_path)


if __name__ == "__main__":
    main()
