"""2026-06以后被动直贴日度聚合流入模拟。"""

from __future__ import annotations

import calendar
import hashlib
from collections import defaultdict
from datetime import date

from .aggregator import RATE_BUCKET_WIDTH, rate_bucket_low
from .calendar import BusinessCalendar, maturity_month_bounds, month_end_crossings
from .db import BillDatabase, cents_to_money
from .domain import Bill, BillType, Source


ACTUAL_DIRECT_END = date(2026, 5, 31)


def ensure_direct_forecasts(
    database: BillDatabase,
    business_calendar: BusinessCalendar,
    end: date,
    *,
    actual_end: date = ACTUAL_DIRECT_END,
    bucket_width: float = RATE_BUCKET_WIDTH,
) -> int:
    """按上年同月聚合结构×上月同比系数生成合成聚合批次。"""

    if end <= actual_end:
        return 0
    inserted = 0
    current = date(actual_end.year, actual_end.month, 1)
    current = _add_months(current, 1)
    last_month = date(end.year, end.month, 1)
    while current <= last_month:
        inserted += _forecast_month(
            database,
            business_calendar,
            current,
            bucket_width,
        )
        current = _add_months(current, 1)
    return inserted


def _forecast_month(
    database: BillDatabase,
    business_calendar: BusinessCalendar,
    target_month: date,
    bucket_width: float,
) -> int:
    source_month = _add_months(target_month, -12)
    previous_month = _add_months(target_month, -1)
    previous_year_month = _add_months(target_month, -13)
    previous_total = _direct_month_total(database, previous_month)
    previous_year_total = _direct_month_total(database, previous_year_month)
    factor = (
        previous_total / previous_year_total
        if previous_year_total > 0
        else 1.0
    )
    rows = _direct_month_rows(database, source_month)
    if not rows:
        return 0

    buckets: dict[tuple, float] = defaultdict(float)
    contractual_by_bucket: dict[tuple, date] = {}
    for row in rows:
        donor_buy = date.fromisoformat(row["buy_date"])
        donor_contractual = date.fromisoformat(
            row["contractual_maturity_date"]
        )
        target_buy = _map_day(donor_buy, target_month)
        crossings = month_end_crossings(donor_buy, donor_contractual)
        maturity_start, maturity_end = maturity_month_bounds(
            target_buy,
            crossings,
        )
        contractual = date(
            maturity_start.year,
            maturity_start.month,
            min(donor_contractual.day, maturity_end.day),
        )
        adjusted = business_calendar.adjusted_maturity(contractual)
        bucket = rate_bucket_low(float(row["buy_rate"]), bucket_width)
        key = (
            target_buy,
            BillType(row["bill_type"]),
            bucket,
            adjusted,
            bool(row["is_key_sector"]),
        )
        buckets[key] += int(row["face_value_cents"]) / 100.0 * factor
        contractual_by_bucket[key] = min(
            contractual_by_bucket.get(key, contractual),
            contractual,
        )

    source_file = f"FORECAST_DIRECT:{target_month:%Y-%m}"
    records = []
    for sequence, (key, amount) in enumerate(sorted(buckets.items())):
        buy_date, bill_type, bucket, adjusted, is_key = key
        amount_cents = round(amount * 100)
        if amount_cents <= 0:
            continue
        payload = "|".join(
            (
                source_file,
                buy_date.isoformat(),
                bill_type.value,
                f"{bucket:.6f}",
                adjusted.isoformat(),
                str(int(is_key)),
            )
        )
        bill_id = "F" + hashlib.sha256(
            payload.encode("utf-8")
        ).hexdigest()[:24].upper()
        project_code = 12501 if bill_type is BillType.SILVER else 12502
        bill = Bill(
            bill_id=bill_id,
            project_code=project_code,
            source=Source.DIRECT,
            bill_type=bill_type,
            face_value=cents_to_money(amount_cents),
            remaining_face_value=cents_to_money(amount_cents),
            buy_rate=bucket,
            buy_date=buy_date,
            issue_date=None,
            contractual_maturity_date=contractual_by_bucket[key],
            adjusted_maturity_date=adjusted,
            is_key_sector=is_key,
        )
        records.append(
            (
                bill,
                source_file,
                "daily_aggregate",
                sequence + 1,
                f"factor={factor:.12f};template={source_month:%Y-%m}",
            )
        )
    return database.insert_bills_batch(records)


def _direct_month_total(database: BillDatabase, month: date) -> float:
    start, end = _month_bounds(month)
    connection = database.connect()
    try:
        value = connection.execute(
            """
            SELECT COALESCE(SUM(face_value_cents),0)/100.0
            FROM bills
            WHERE source='direct' AND buy_date BETWEEN ? AND ?
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchone()[0]
    finally:
        connection.close()
    return float(value)


def _direct_month_rows(database: BillDatabase, month: date):
    start, end = _month_bounds(month)
    connection = database.connect()
    try:
        return connection.execute(
            """
            SELECT buy_date, bill_type, buy_rate, face_value_cents,
                   contractual_maturity_date, is_key_sector
            FROM bills
            WHERE source='direct' AND buy_date BETWEEN ? AND ?
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()
    finally:
        connection.close()


def _month_bounds(month: date) -> tuple[date, date]:
    last = calendar.monthrange(month.year, month.month)[1]
    return date(month.year, month.month, 1), date(month.year, month.month, last)


def _map_day(donor: date, target_month: date) -> date:
    last = calendar.monthrange(target_month.year, target_month.month)[1]
    return date(target_month.year, target_month.month, min(donor.day, last))


def _add_months(day: date, months: int) -> date:
    ordinal = day.year * 12 + day.month - 1 + months
    year, month_index = divmod(ordinal, 12)
    month = month_index + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))
