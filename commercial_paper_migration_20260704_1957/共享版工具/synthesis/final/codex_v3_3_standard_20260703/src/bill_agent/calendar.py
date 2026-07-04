"""自然日账本、工作日顺延与跨月末期限。"""

from __future__ import annotations

import calendar as month_calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable


@dataclass(frozen=True, slots=True)
class BusinessCalendar:
    """普通周六日休息，排除法定节假日，并支持调休周末上班。

    节假日从配置/数据层注入，避免把某一年度国务院安排写死在算法里。
    调休工作日优先于普通周末规则。
    """

    holidays: frozenset[date] = field(default_factory=frozenset)
    working_weekends: frozenset[date] = field(default_factory=frozenset)

    @classmethod
    def from_dates(
        cls,
        holidays: Iterable[date],
        working_weekends: Iterable[date] = (),
    ) -> "BusinessCalendar":
        return cls(frozenset(holidays), frozenset(working_weekends))

    def is_workday(self, day: date) -> bool:
        if day in self.working_weekends:
            return True
        return day.weekday() < 5 and day not in self.holidays

    def following_workday(self, day: date) -> date:
        candidate = day
        while not self.is_workday(candidate):
            candidate += timedelta(days=1)
        return candidate

    def next_workday(self, day: date) -> date:
        return self.following_workday(day + timedelta(days=1))

    def adjusted_maturity(self, contractual_maturity: date) -> date:
        return self.following_workday(contractual_maturity)

    def calendar_days(
        self,
        start: date,
        end: date,
        *,
        inclusive: bool = True,
    ) -> list[date]:
        if end < start:
            raise ValueError("结束日不得早于开始日")
        stop = end + timedelta(days=1) if inclusive else end
        result: list[date] = []
        current = start
        while current < stop:
            result.append(current)
            current += timedelta(days=1)
        return result


def month_end_crossings(decision_date: date, maturity_date: date) -> int:
    """计算从当前月份到到期月份跨越的月末数。

    同月为0，次月为1；月内日期变化不会改变结果。
    """

    crossings = (
        12 * (maturity_date.year - decision_date.year)
        + maturity_date.month
        - decision_date.month
    )
    if crossings < 0:
        raise ValueError("到期月份早于决策月份")
    return crossings


def market_tenor(decision_date: date, maturity_date: date) -> str:
    """把到期月份统一映射为市场曲线期限，超过6M使用6M。"""

    crossings = month_end_crossings(decision_date, maturity_date)
    return "ON" if crossings == 0 else f"{min(crossings, 6)}M"


def maturity_month_bounds(
    decision_date: date,
    crossings: int,
) -> tuple[date, date]:
    """返回跨指定月末数对应月份的首末日。"""

    if crossings < 0:
        raise ValueError("跨月末数不得为负")
    ordinal = decision_date.year * 12 + decision_date.month - 1 + crossings
    year, month_index = divmod(ordinal, 12)
    month = month_index + 1
    last_day = month_calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)
