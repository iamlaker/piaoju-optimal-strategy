"""逐票持仓到六维LP决策单元的聚合。"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Mapping

from .calendar import month_end_crossings
from .db import cents_to_money
from .domain import BillType, Source


RATE_BUCKET_WIDTH = 0.0001  # 1bp；利率是关键决策变量，不允许更粗分档。


def _mapping_has(row: Mapping[str, object] | sqlite3.Row, key: str) -> bool:
    return key in (row.keys() if hasattr(row, "keys") else row)


@dataclass(frozen=True, order=True, slots=True)
class GroupKey:
    source: Source
    bill_type: BillType
    month_end_crossings: int
    rate_bucket_low: float
    maturity_year_month: str
    is_key_sector: bool
    bill_weight: float = 0.0
    adjusted_maturity_date: str = ""

    def serialise(self) -> str:
        return "|".join(
            (
                self.source.value,
                self.bill_type.value,
                str(self.month_end_crossings),
                f"{self.rate_bucket_low:.6f}",
                self.maturity_year_month,
                str(int(self.is_key_sector)),
                f"{self.bill_weight:.6f}",
                self.adjusted_maturity_date,
            )
        )


@dataclass(slots=True)
class AggregateGroup:
    key: GroupKey
    total_amount: float = 0.0
    bill_count: int = 0
    weighted_buy_rate_numerator: float = 0.0

    @property
    def weighted_buy_rate(self) -> float:
        if self.total_amount == 0:
            return 0.0
        return self.weighted_buy_rate_numerator / self.total_amount

    def add(self, amount: float, buy_rate: float) -> None:
        self.total_amount += amount
        self.bill_count += 1
        self.weighted_buy_rate_numerator += amount * buy_rate


def rate_bucket_low(
    rate: float,
    width: float = RATE_BUCKET_WIDTH,
) -> float:
    if width <= 0:
        raise ValueError("利率分档宽度必须大于0")
    return math.floor(rate / width + 0.5 + 1e-12) * width


def aggregate_holdings(
    rows: Iterable[Mapping[str, object] | sqlite3.Row],
    decision_date: date,
    *,
    bucket_width: float = RATE_BUCKET_WIDTH,
) -> dict[GroupKey, AggregateGroup]:
    result: dict[GroupKey, AggregateGroup] = {}
    for row in rows:
        maturity = date.fromisoformat(str(row["adjusted_maturity_date"]))
        if maturity <= decision_date:
            continue
        amount = cents_to_money(int(row["remaining_face_value_cents"]))
        if amount <= 0:
            continue
        buy_rate = float(row["buy_rate"])
        key = GroupKey(
            source=Source(str(row["source"])),
            bill_type=BillType(str(row["bill_type"])),
            month_end_crossings=month_end_crossings(
                decision_date,
                maturity,
            ),
            rate_bucket_low=rate_bucket_low(buy_rate, bucket_width),
            maturity_year_month=maturity.strftime("%Y-%m"),
            is_key_sector=bool(row["is_key_sector"]),
            bill_weight=float(row["bill_weight"])
            if _mapping_has(row, "bill_weight")
            else 0.0,
            adjusted_maturity_date=maturity.isoformat(),
        )
        group = result.setdefault(key, AggregateGroup(key))
        group.add(amount, buy_rate)
    return result
