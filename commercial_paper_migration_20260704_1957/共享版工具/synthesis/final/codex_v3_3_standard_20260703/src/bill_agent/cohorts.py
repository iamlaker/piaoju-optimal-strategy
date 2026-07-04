"""转贴银票按实际结清月份归族的均匀到期批次。"""

from __future__ import annotations

from datetime import date, timedelta
from dataclasses import dataclass

from .calendar import BusinessCalendar, maturity_month_bounds


@dataclass(frozen=True, slots=True)
class BuyCohort:
    contractual_maturity_date: date
    maturity_date: date
    buy_fraction: float


def build_uniform_buy_cohorts(
    *,
    buy_date: date,
    crossings: int,
    market_rate: float,
    business_calendar: BusinessCalendar,
    family_prefix: str = "active-silver",
) -> list[BuyCohort]:
    """按实际结清月份归族，并在该族的合同到期自然日间等额分配。

    顺延后跨月的月末票归入下一个期限族。例如站在2025年4月，
    5月31日合同到期、6月3日实际结清的票属于2M，而不是1M。
    """

    month_start, month_end = maturity_month_bounds(buy_date, crossings)
    previous_month_end = month_start - timedelta(days=1)
    candidate_start = previous_month_end.replace(day=1)
    contractual_days: list[date] = []
    current = candidate_start
    while current <= month_end:
        adjusted = business_calendar.adjusted_maturity(current)
        if (
            current > buy_date
            and adjusted.year == month_start.year
            and adjusted.month == month_start.month
        ):
            contractual_days.append(current)
        current += timedelta(days=1)
    if not contractual_days:
        raise ValueError("目标实际结清月份没有可生成的合同到期日")
    total_days = len(contractual_days)
    return [
        BuyCohort(
            contractual_maturity_date=contractual,
            maturity_date=business_calendar.adjusted_maturity(contractual),
            buy_fraction=1 / total_days,
        )
        for contractual in contractual_days
    ]
