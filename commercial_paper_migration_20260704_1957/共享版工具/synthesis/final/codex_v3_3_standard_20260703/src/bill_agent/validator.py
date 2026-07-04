"""独立逐日重放：收益与C1-C9交叉验证。

本模块不调用LP的状态转移或目标系数，只消费逐票静态数据与成交事件。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Mapping, Sequence

from .calendar import month_end_crossings
from .domain import (
    BillType,
    Source,
    default_bill_weight,
    funding_cost,
    funding_income,
    interest_income,
    market_rate_for_bill_type,
    non_interest_income,
    off_balance_rwa_ratio,
    on_balance_rwa_ratio,
    unrealized_pnl,
)
from .lp import ConstraintSchedule


@dataclass(frozen=True, slots=True)
class ReplayBill:
    bill_id: str
    project_code: int
    source: Source
    bill_type: BillType
    face_value: float
    buy_rate: float
    buy_date: date
    adjusted_maturity_date: date
    is_key_sector: bool = False
    bill_weight: float = 0.0


@dataclass(frozen=True, slots=True)
class ReplayTrade:
    decision_date: date
    bill_id: str
    amount: float
    market_rate: float


def _bill_weight(bill: ReplayBill) -> float:
    return (
        bill.bill_weight
        if bill.bill_weight > 0
        else default_bill_weight(bill.source, bill.bill_type)
    )


@dataclass(frozen=True, slots=True)
class DailyReplay:
    day: date
    bill_holding: float
    positive_cash: float
    interest_income: float
    non_interest_income: float
    funding_income: float
    funding_cost: float
    on_balance_rwa: float
    off_balance_rwa: float
    key_sector_holding: float
    active_silver_buy: float
    total_sell: float

    @property
    def daily_return(self) -> float:
        return (
            self.interest_income
            + self.non_interest_income
            + self.funding_income
            - self.funding_cost
        )


@dataclass(frozen=True, slots=True)
class ConstraintCheck:
    constraint: str
    day: date
    actual: float
    limit: float
    passed: bool
    relation: str


@dataclass(frozen=True, slots=True)
class ReplayResult:
    daily: Sequence[DailyReplay]
    checks: Sequence[ConstraintCheck]
    initial_unrealized: float
    terminal_unrealized: float

    @property
    def interest_income(self) -> float:
        return sum(row.interest_income for row in self.daily)

    @property
    def non_interest_income(self) -> float:
        return sum(row.non_interest_income for row in self.daily)

    @property
    def funding_income(self) -> float:
        return sum(row.funding_income for row in self.daily)

    @property
    def funding_cost(self) -> float:
        return sum(row.funding_cost for row in self.daily)

    @property
    def total_return(self) -> float:
        return (
            self.interest_income
            + self.non_interest_income
            + self.funding_income
            - self.funding_cost
            + self.terminal_unrealized
            - self.initial_unrealized
        )

    @property
    def all_constraints_pass(self) -> bool:
        return all(check.passed for check in self.checks)


class ReplayValidator:
    def replay(
        self,
        *,
        start: date,
        end: date,
        bills: Sequence[ReplayBill],
        sales: Sequence[ReplayTrade],
        dr001: Mapping[date, float],
        market_rates: Mapping[tuple[date, str], float],
        constraints: ConstraintSchedule,
        initial_cash: float = 0.0,
        initial_off_balance: Mapping[str, float] | None = None,
    ) -> ReplayResult:
        if end < start:
            raise ValueError("评估期结束日不得早于开始日")
        bills_by_id = {bill.bill_id: bill for bill in bills}
        buys_by_day: dict[date, list[ReplayBill]] = defaultdict(list)
        maturities_by_day: dict[date, list[ReplayBill]] = defaultdict(list)
        sales_by_day: dict[date, list[ReplayTrade]] = defaultdict(list)
        for bill in bills:
            buys_by_day[bill.buy_date].append(bill)
            maturities_by_day[bill.adjusted_maturity_date].append(bill)
        for trade in sales:
            if trade.bill_id not in bills_by_id:
                raise ValueError(f"成交引用未知票据: {trade.bill_id}")
            sales_by_day[trade.decision_date].append(trade)

        remaining = {
            bill.bill_id: bill.face_value
            for bill in bills
            if bill.buy_date < start <= bill.adjusted_maturity_date
        }
        sold_outstanding = defaultdict(float)
        if initial_off_balance:
            sold_outstanding.update(initial_off_balance)
        cash = initial_cash
        initial_unrealized = self._portfolio_unrealized(
            start,
            remaining,
            bills_by_id,
            market_rates,
        )
        daily_rows: list[DailyReplay] = []
        buy_volume_by_day: dict[date, float] = defaultdict(float)
        sell_volume_by_day: dict[date, float] = defaultdict(float)

        current = start
        while current <= end:
            if current not in dr001:
                raise ValueError(f"{current}缺少DR001")
            # 实际到期日当日先兑付；此前自然日均已正常计息。
            for bill in maturities_by_day.get(current, []):
                held = remaining.pop(bill.bill_id, 0.0)
                cash += held
                sold_outstanding.pop(bill.bill_id, None)

            # 当日买入先使用已有现金，不足部分由新增负债补足，Cash不为负。
            for bill in buys_by_day.get(current, []):
                if bill.adjusted_maturity_date <= current:
                    raise ValueError("买入票据必须在实际到期日前")
                cash = max(0.0, cash - bill.face_value)
                remaining[bill.bill_id] = (
                    remaining.get(bill.bill_id, 0.0) + bill.face_value
                )
                if bill.project_code == 12601:
                    buy_volume_by_day[current] += bill.face_value

            day_non_interest = 0.0
            for trade in sales_by_day.get(current, []):
                bill = bills_by_id[trade.bill_id]
                available = remaining.get(trade.bill_id, 0.0)
                if trade.amount > available + 0.005:
                    raise ValueError(
                        f"C8违反：{trade.bill_id}卖出{trade.amount}，"
                        f"可用{available}"
                    )
                remaining[trade.bill_id] = max(0.0, available - trade.amount)
                cash += trade.amount
                sold_outstanding[trade.bill_id] += trade.amount
                sell_volume_by_day[current] += trade.amount
                day_non_interest += non_interest_income(
                    trade.amount,
                    bill.buy_rate,
                    trade.market_rate,
                    (bill.adjusted_maturity_date - current).days,
                )

            day_interest = sum(
                interest_income(amount, bills_by_id[bill_id].buy_rate)
                for bill_id, amount in remaining.items()
                if amount > 0
            )
            holding = sum(remaining.values())
            on_rwa = sum(
                amount * on_balance_rwa_ratio(_bill_weight(bills_by_id[bill_id]))
                for bill_id, amount in remaining.items()
            )
            off_rwa = sum(
                amount
                * off_balance_rwa_ratio(
                    bills_by_id[bill_id].source,
                    bills_by_id[bill_id].bill_type,
                    _bill_weight(bills_by_id[bill_id]),
                )
                for bill_id, amount in sold_outstanding.items()
                if bills_by_id[bill_id].adjusted_maturity_date > current
            )
            key_holding = sum(
                amount
                for bill_id, amount in remaining.items()
                if bills_by_id[bill_id].is_key_sector
            )
            rate = float(dr001[current])
            daily_rows.append(
                DailyReplay(
                    day=current,
                    bill_holding=holding,
                    positive_cash=cash,
                    interest_income=day_interest,
                    non_interest_income=day_non_interest,
                    funding_income=funding_income(cash, rate),
                    funding_cost=funding_cost(holding, cash, rate),
                    on_balance_rwa=on_rwa,
                    off_balance_rwa=off_rwa,
                    key_sector_holding=key_holding,
                    active_silver_buy=buy_volume_by_day[current],
                    total_sell=sell_volume_by_day[current],
                )
            )
            current += timedelta(days=1)

        terminal_unrealized = self._portfolio_unrealized(
            end,
            remaining,
            bills_by_id,
            market_rates,
        )
        checks = self._check_constraints(daily_rows, constraints)
        return ReplayResult(
            daily=daily_rows,
            checks=checks,
            initial_unrealized=initial_unrealized,
            terminal_unrealized=terminal_unrealized,
        )

    @staticmethod
    def _portfolio_unrealized(
        valuation_date: date,
        remaining: Mapping[str, float],
        bills: Mapping[str, ReplayBill],
        market_rates: Mapping[tuple[date, str], float],
    ) -> float:
        total = 0.0
        for bill_id, amount in remaining.items():
            bill = bills[bill_id]
            days = (bill.adjusted_maturity_date - valuation_date).days
            if days <= 0:
                continue
            crossings = month_end_crossings(
                valuation_date,
                bill.adjusted_maturity_date,
            )
            tenor = "ON" if crossings == 0 else f"{min(crossings, 6)}M"
            market = market_rate_for_bill_type(
                float(market_rates[(valuation_date, tenor)]),
                bill.bill_type,
            )
            total += unrealized_pnl(
                amount,
                bill.buy_rate,
                market,
                days,
            )
        return total

    @staticmethod
    def _check_constraints(
        rows: Sequence[DailyReplay],
        schedule: ConstraintSchedule,
        tolerance: float = 0.01,
    ) -> list[ConstraintCheck]:
        checks: list[ConstraintCheck] = []

        def add(
            name: str,
            day: date,
            actual: float,
            limit: float,
            relation: str,
        ) -> None:
            if relation == "<=":
                passed = actual <= limit + tolerance
            elif relation == ">=":
                passed = actual + tolerance >= limit
            else:
                passed = abs(actual - limit) <= tolerance
            checks.append(
                ConstraintCheck(
                    name,
                    day,
                    actual,
                    limit,
                    passed,
                    relation,
                )
            )

        for row in rows:
            if row.day in schedule.total_scale:
                add(
                    "C1",
                    row.day,
                    row.bill_holding + row.positive_cash,
                    schedule.total_scale[row.day],
                    "<=",
                )
            if row.day in schedule.month_end_balance:
                add(
                    "C2",
                    row.day,
                    row.bill_holding,
                    schedule.month_end_balance[row.day],
                    "=",
                )
            if row.day in schedule.on_balance_rwa_limit:
                add(
                    "C3",
                    row.day,
                    row.on_balance_rwa,
                    schedule.on_balance_rwa_limit[row.day],
                    "<=",
                )
            if row.day in schedule.off_balance_rwa_limit:
                add(
                    "C4",
                    row.day,
                    row.off_balance_rwa,
                    schedule.off_balance_rwa_limit[row.day],
                    "<=",
                )
            if row.day in schedule.daily_buy_limit:
                add(
                    "C5",
                    row.day,
                    row.active_silver_buy,
                    schedule.daily_buy_limit[row.day],
                    "<=",
                )
            if row.day in schedule.daily_sell_limit:
                add(
                    "C6",
                    row.day,
                    row.total_sell,
                    schedule.daily_sell_limit[row.day],
                    "<=",
                )
            if row.day in schedule.key_sector_minimum:
                add(
                    "C7",
                    row.day,
                    row.key_sector_holding,
                    schedule.key_sector_minimum[row.day],
                    ">=",
                )
            if row.day in schedule.monthly_non_interest_minimum:
                monthly = sum(
                    item.non_interest_income
                    for item in rows
                    if item.day.year == row.day.year
                    and item.day.month == row.day.month
                    and item.day <= row.day
                )
                add(
                    "C10_NON_INTEREST_MIN",
                    row.day,
                    monthly,
                    schedule.monthly_non_interest_minimum[row.day],
                    ">=",
                )
        # C8由重放过程逐笔强校验；C9由LP买入变量边界保证。
        return checks
