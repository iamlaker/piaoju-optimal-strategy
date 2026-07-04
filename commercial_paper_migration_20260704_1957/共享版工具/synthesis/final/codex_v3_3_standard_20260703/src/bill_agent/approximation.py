"""LP problem compression for engineering approximations."""

from __future__ import annotations

import calendar as month_calendar
from dataclasses import dataclass
from datetime import date
from typing import Mapping

from .lp import LPBuyFamily, LPGroup, LPInput


@dataclass(frozen=True, slots=True)
class ApproximationConfig:
    maturity: str = "five_period"  # "five_period", "month", or "ten_day"


def compress_problem(
    problem: LPInput,
    config: ApproximationConfig = ApproximationConfig(),
) -> LPInput:
    """Merge full-fidelity LP groups into coarser economic buckets."""

    group_mapping: dict[str, str] = {}
    groups: dict[str, LPGroup] = {}
    initial_amount: dict[str, float] = {}
    weighted_rate: dict[str, float] = {}
    passive_amount: dict[tuple[date, str], float] = {}

    for group in problem.groups:
        merged_id, merged_maturity, merged_rate = _merged_terms(
            group,
            config,
        )
        group_mapping[group.group_id] = merged_id
        if merged_id not in groups:
            groups[merged_id] = LPGroup(
                group_id=merged_id,
                source=group.source,
                bill_type=group.bill_type,
                maturity_date=merged_maturity,
                buy_rate=merged_rate,
                is_key_sector=group.is_key_sector,
                on_balance_rwa_weight=group.on_balance_rwa_weight,
                off_balance_rwa_weight=group.off_balance_rwa_weight,
                sell_allowed=group.sell_allowed,
            )
        initial_amount[merged_id] = (
            initial_amount.get(merged_id, 0.0) + group.initial_holding
        )
        weighted_rate[merged_id] = weighted_rate.get(merged_id, 0.0) + (
            group.initial_holding * group.buy_rate
        )

    for (day, group_id), amount in problem.passive_inflows.items():
        merged_id = group_mapping[group_id]
        passive_amount[(day, merged_id)] = (
            passive_amount.get((day, merged_id), 0.0) + amount
        )

    compressed_groups: dict[str, LPGroup] = {}
    for group_id, group in groups.items():
        initial = initial_amount.get(group_id, 0.0)
        rate = (
            weighted_rate[group_id] / initial
            if initial > 0 and weighted_rate.get(group_id)
            else group.buy_rate
        )
        compressed_groups[group_id] = LPGroup(
            group_id=group.group_id,
            source=group.source,
            bill_type=group.bill_type,
            maturity_date=group.maturity_date,
            buy_rate=rate,
            is_key_sector=group.is_key_sector,
            initial_holding=initial,
            on_balance_rwa_weight=group.on_balance_rwa_weight,
            off_balance_rwa_weight=group.off_balance_rwa_weight,
            sell_allowed=group.sell_allowed,
        )

    compressed_families = _compress_families(
        problem.buy_families,
        group_mapping,
    )
    return LPInput(
        dates=problem.dates,
        groups=list(compressed_groups.values()),
        dr001=problem.dr001,
        market_rates=problem.market_rates,
        constraints=problem.constraints,
        buy_families=compressed_families,
        passive_inflows=passive_amount,
        initial_cash=problem.initial_cash,
        trade_dates=problem.trade_dates,
        initial_off_balance_rwa=problem.initial_off_balance_rwa,
        amount_scale=problem.amount_scale,
    )


def _compress_families(
    families: list[LPBuyFamily] | tuple[LPBuyFamily, ...],
    group_mapping: Mapping[str, str],
) -> list[LPBuyFamily]:
    result: list[LPBuyFamily] = []
    for family in families:
        allocations: dict[str, float] = {}
        for group_id, fraction in family.allocations.items():
            merged_id = group_mapping[group_id]
            allocations[merged_id] = allocations.get(merged_id, 0.0) + fraction
        result.append(
            LPBuyFamily(
                family_id=family.family_id,
                buy_date=family.buy_date,
                tenor_crossings=family.tenor_crossings,
                market_rate=family.market_rate,
                allocations=allocations,
            )
        )
    return result


def _merged_terms(
    group: LPGroup,
    config: ApproximationConfig,
) -> tuple[str, date, float]:
    maturity = _representative_maturity(group.maturity_date, config.maturity)
    # Rate is a core decision variable: keep exact integer bp.
    rate_bp = round(group.buy_rate * 10_000)
    rate = rate_bp / 10_000.0
    return (
        "|".join(
            (
                "APPROX",
                group.source.value,
                group.bill_type.value,
                maturity.isoformat(),
                str(rate_bp),
                str(int(group.is_key_sector)),
            )
        ),
        maturity,
        rate,
    )


def _representative_maturity(day: date, mode: str) -> date:
    if mode == "five_period":
        last_day = month_calendar.monthrange(day.year, day.month)[1]
        if day.day <= 3:
            return date(day.year, day.month, 3)
        if day.day <= 10:
            return date(day.year, day.month, 10)
        if day.day <= 20:
            return date(day.year, day.month, 20)
        if day.day > last_day - 3:
            return date(day.year, day.month, last_day)
        return date(day.year, day.month, last_day - 3)
    if mode == "month":
        last_day = month_calendar.monthrange(day.year, day.month)[1]
        return date(day.year, day.month, last_day)
    if mode == "ten_day":
        end_day = 10 if day.day <= 10 else 20 if day.day <= 20 else (
            month_calendar.monthrange(day.year, day.month)[1]
        )
        return date(day.year, day.month, end_day)
    raise ValueError("maturity must be 'five_period', 'month' or 'ten_day'")
