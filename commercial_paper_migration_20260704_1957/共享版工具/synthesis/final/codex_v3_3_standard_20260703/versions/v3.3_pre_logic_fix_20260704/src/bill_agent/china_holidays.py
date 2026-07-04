"""中国法定节假日（2025-2026）默认配置。

来源：
- 2025: https://www.forestry.gov.cn/c/www/szxx/594663.jhtml
- 2026: https://www.beijing.gov.cn/fuwu/bmfw/sy/jrts/202511/t20251104_4258838.html

国务院通知中的调休周末上班日按用户最新口径视为工作日，并优先于普通周末
判断。更远年份由部署参数注入。
"""

from __future__ import annotations

from datetime import date, timedelta

from .calendar import BusinessCalendar


def _range(start: date, end: date) -> set[date]:
    return {
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
    }


HOLIDAYS_2025 = (
    {date(2025, 1, 1)}
    | _range(date(2025, 1, 28), date(2025, 2, 4))
    | _range(date(2025, 4, 4), date(2025, 4, 6))
    | _range(date(2025, 5, 1), date(2025, 5, 5))
    | _range(date(2025, 5, 31), date(2025, 6, 2))
    | _range(date(2025, 10, 1), date(2025, 10, 8))
)

HOLIDAYS_2026 = (
    _range(date(2026, 1, 1), date(2026, 1, 3))
    | _range(date(2026, 2, 15), date(2026, 2, 23))
    | _range(date(2026, 4, 4), date(2026, 4, 6))
    | _range(date(2026, 5, 1), date(2026, 5, 5))
    | _range(date(2026, 6, 19), date(2026, 6, 21))
    | _range(date(2026, 9, 25), date(2026, 9, 27))
    | _range(date(2026, 10, 1), date(2026, 10, 7))
)

WORKING_WEEKENDS_2025 = {
    date(2025, 1, 26),
    date(2025, 2, 8),
    date(2025, 4, 27),
    date(2025, 9, 28),
    date(2025, 10, 11),
}

WORKING_WEEKENDS_2026 = {
    date(2026, 1, 4),
    date(2026, 2, 14),
    date(2026, 2, 28),
    date(2026, 5, 9),
    date(2026, 9, 20),
    date(2026, 10, 10),
}

DEFAULT_CHINA_CALENDAR = BusinessCalendar.from_dates(
    HOLIDAYS_2025 | HOLIDAYS_2026,
    WORKING_WEEKENDS_2025 | WORKING_WEEKENDS_2026,
)
