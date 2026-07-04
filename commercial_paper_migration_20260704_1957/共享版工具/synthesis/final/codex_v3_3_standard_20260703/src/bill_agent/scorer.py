"""同质组内确定性落票。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Mapping

from .aggregator import RATE_BUCKET_WIDTH, GroupKey, rate_bucket_low
from .calendar import month_end_crossings
from .db import cents_to_money
from .domain import BillType, Source


def _mapping_has(row: Mapping[str, object] | sqlite3.Row, key: str) -> bool:
    return key in (row.keys() if hasattr(row, "keys") else row)


@dataclass(frozen=True, slots=True)
class ScoreWeights:
    """兼容旧配置；日级到期+1bp后组内已同质，不再参与排序。"""

    spread: float = 1.0
    tenor: float = 1.0
    rwa: float = 1.0


@dataclass(frozen=True, slots=True)
class ExecutionSlice:
    bill_id: str
    amount: float
    score: float
    buy_rate: float
    remaining_days: int


def select_for_sale(
    rows: Iterable[Mapping[str, object] | sqlite3.Row],
    *,
    group_key: GroupKey,
    target_amount: float,
    decision_date: date,
    market_rate: float,
    weights: ScoreWeights = ScoreWeights(),
    bucket_width: float = RATE_BUCKET_WIDTH,
) -> list[ExecutionSlice]:
    if target_amount < 0:
        raise ValueError("目标卖出金额不得为负")
    candidates: list[ExecutionSlice] = []
    for row in rows:
        if str(row["status"]) != "holding":
            continue
        source = Source(str(row["source"]))
        bill_type = BillType(str(row["bill_type"]))
        maturity = date.fromisoformat(str(row["adjusted_maturity_date"]))
        buy_rate = rate_bucket_low(float(row["buy_rate"]), bucket_width)
        row_key = GroupKey(
            source=source,
            bill_type=bill_type,
            month_end_crossings=month_end_crossings(decision_date, maturity),
            rate_bucket_low=rate_bucket_low(buy_rate, bucket_width),
            maturity_year_month=maturity.strftime("%Y-%m"),
            is_key_sector=bool(row["is_key_sector"]),
            bill_weight=float(row["bill_weight"])
            if _mapping_has(row, "bill_weight")
            else group_key.bill_weight,
            adjusted_maturity_date=(
                maturity.isoformat()
                if group_key.adjusted_maturity_date
                else ""
            ),
        )
        if row_key != group_key:
            continue
        remaining_days = (maturity - decision_date).days
        if remaining_days <= 0:
            continue
        candidates.append(
            ExecutionSlice(
                bill_id=str(row["id"]),
                amount=cents_to_money(int(row["remaining_face_value_cents"])),
                score=0.0,
                buy_rate=buy_rate,
                remaining_days=remaining_days,
            )
        )

    # ponytail: LP组已按来源/类型/到期日/1bp/重点领域聚合，同组经济属性同质。
    candidates.sort(key=lambda candidate: candidate.bill_id)
    selected: list[ExecutionSlice] = []
    remaining_target = target_amount
    for candidate in candidates:
        if remaining_target <= 1e-8:
            break
        amount = min(candidate.amount, remaining_target)
        selected.append(
            ExecutionSlice(
                bill_id=candidate.bill_id,
                amount=amount,
                score=candidate.score,
                buy_rate=candidate.buy_rate,
                remaining_days=candidate.remaining_days,
            )
        )
        remaining_target -= amount
    if remaining_target > 0.01:
        raise ValueError(f"组内可用持仓不足，缺口{remaining_target:.2f}元")
    return selected
