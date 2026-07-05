"""精确到期日库存网络与滚动线性规划。"""

from __future__ import annotations

from array import array
import gc
import os
from pathlib import Path
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date
from itertools import repeat
from typing import Iterator, Mapping, Sequence

import numpy as np
from scipy.optimize import OptimizeResult, linprog
from scipy.sparse import csc_array, csr_matrix, hstack, lil_matrix, vstack

from .calendar import market_tenor
from .domain import BillType, ObjectiveMode, Source, market_rate_for_bill_type


@dataclass(frozen=True, slots=True)
class LPGroup:
    group_id: str
    source: Source
    bill_type: BillType
    maturity_date: date
    buy_rate: float
    is_key_sector: bool = False
    initial_holding: float = 0.0
    on_balance_rwa_weight: float = 0.0
    off_balance_rwa_weight: float = 0.0
    sell_allowed: bool = True


@dataclass(frozen=True, slots=True)
class LPBuyFamily:
    family_id: str
    buy_date: date
    tenor_crossings: int
    market_rate: float
    allocations: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class ConstraintSchedule:
    total_scale: Mapping[date, float]
    month_end_balance: Mapping[date, float] = field(default_factory=dict)
    on_balance_rwa_limit: Mapping[date, float] = field(default_factory=dict)
    off_balance_rwa_limit: Mapping[date, float] = field(default_factory=dict)
    total_rwa_limit: Mapping[date, float] = field(default_factory=dict)
    daily_buy_limit: Mapping[date, float] = field(default_factory=dict)
    daily_sell_limit: Mapping[date, float] = field(default_factory=dict)
    key_sector_minimum: Mapping[date, float] = field(default_factory=dict)
    monthly_non_interest_minimum: Mapping[date, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LPInput:
    dates: Sequence[date]
    groups: Sequence[LPGroup]
    dr001: Mapping[date, float]
    market_rates: Mapping[tuple[date, str], float]
    constraints: ConstraintSchedule
    buy_families: Sequence[LPBuyFamily] = field(default_factory=tuple)
    passive_inflows: Mapping[tuple[date, str], float] = field(
        default_factory=dict
    )
    initial_cash: float = 0.0
    trade_dates: frozenset[date] | None = None
    initial_off_balance_rwa: Mapping[date, float] = field(
        default_factory=dict
    )
    objective_mode: ObjectiveMode = ObjectiveMode.COMPREHENSIVE_RETURN
    amount_scale: float = 100_000_000.0


class GridVariableMap(Mapping[tuple[int, int], int]):
    """Compact replacement for millions of Python tuple dictionary keys."""

    def __init__(self, grid: np.ndarray):
        self.grid = grid
        self._size = int(np.count_nonzero(grid >= 0))

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[tuple[int, int], int],
        shape: tuple[int, int],
    ) -> "GridVariableMap":
        grid = np.full(shape, -1, dtype=np.int32)
        for (day_index, group_index), variable in values.items():
            grid[day_index, group_index] = variable
        return cls(grid)

    def __getitem__(self, key: tuple[int, int]) -> int:
        if (
            key[0] < 0
            or key[1] < 0
            or key[0] >= self.grid.shape[0]
            or key[1] >= self.grid.shape[1]
        ):
            raise KeyError(key)
        value = int(self.grid[key])
        if value < 0:
            raise KeyError(key)
        return value

    def get(
        self,
        key: tuple[int, int],
        default: int | None = None,
    ) -> int | None:
        if (
            key[0] < 0
            or key[1] < 0
            or key[0] >= self.grid.shape[0]
            or key[1] >= self.grid.shape[1]
        ):
            return default
        value = int(self.grid[key])
        return value if value >= 0 else default

    def __iter__(self) -> Iterator[tuple[int, int]]:
        for day_index, group_index in zip(*np.nonzero(self.grid >= 0)):
            yield int(day_index), int(group_index)

    def __len__(self) -> int:
        return self._size


@dataclass(frozen=True, slots=True)
class VariableIndex:
    buy_map: Mapping[tuple[int, int], int]
    sell_map: Mapping[tuple[int, int], int]
    holding_map: Mapping[tuple[int, int], int]
    cash_map: Mapping[int, int]
    topup_map: Mapping[int, int]
    size: int

    def buy(self, day: int, family: int) -> int:
        return self.buy_map[(day, family)]

    def sell(self, day: int, group: int) -> int:
        return self.sell_map[(day, group)]

    def holding(self, day: int, group: int) -> int:
        return self.holding_map[(day, group)]

    def cash(self, day: int) -> int:
        return self.cash_map[day]

    def liability_topup(self, day: int) -> int:
        return self.topup_map[day]


@dataclass(slots=True)
class LPModel:
    c: np.ndarray
    a_eq: csr_matrix
    b_eq: np.ndarray
    a_ub: csr_matrix
    b_ub: np.ndarray
    bounds: list[tuple[float, float | None]]
    index: VariableIndex
    input_data: LPInput
    eq_labels: list[str]
    ub_labels: list[str]
    relaxable_eq: list[bool]
    relaxable_ub: list[bool]
    objective_constant: float = 0.0


@dataclass(frozen=True, slots=True)
class LPSolution:
    success: bool
    status: int
    message: str
    objective: float | None
    buys: Mapping[tuple[date, str], float]
    sells: Mapping[tuple[date, str], float]
    holdings: Mapping[tuple[date, str], float]
    cash: Mapping[date, float]
    relaxations: Mapping[str, float] = field(default_factory=dict)
    emergency_buys: Mapping[tuple[date, str], float] = field(
        default_factory=dict
    )
    emergency_sells: Mapping[tuple[date, str], float] = field(
        default_factory=dict
    )
    constraint_margins: Mapping[str, float] = field(default_factory=dict)
    shadow_prices: Mapping[str, float] = field(default_factory=dict)


def _tenor_for(group: LPGroup, current: date) -> str:
    return market_tenor(current, group.maturity_date)


def _market_for(
    data: LPInput,
    group: LPGroup,
    current: date,
) -> float:
    return market_rate_for_bill_type(
        data.market_rates[(current, _tenor_for(group, current))],
        group.bill_type,
    )


class LPBuilder:
    def build(self, data: LPInput) -> LPModel:
        dates = list(data.dates)
        groups = list(data.groups)
        families = list(data.buy_families)
        if not dates:
            raise ValueError("评价期不得为空")
        if dates != sorted(dates) or len(set(dates)) != len(dates):
            raise ValueError("评价日期必须严格递增且唯一")
        if data.amount_scale <= 0:
            raise ValueError("金额缩放因子必须大于0")

        group_index_by_id = {
            group.group_id: index for index, group in enumerate(groups)
        }
        if len(group_index_by_id) != len(groups):
            raise ValueError("库存组ID不得重复")
        for family in families:
            if family.buy_date not in dates:
                raise ValueError("买入族日期必须位于评价期内")
            if not family.allocations:
                raise ValueError("买入族必须分配到至少一个库存组")
            if abs(sum(family.allocations.values()) - 1.0) > 1e-9:
                raise ValueError("买入族日度到期分配比例之和必须为1")
            for group_id, fraction in family.allocations.items():
                if group_id not in group_index_by_id or fraction <= 0:
                    raise ValueError("买入族引用未知库存组或非法比例")
                if groups[group_index_by_id[group_id]].maturity_date <= (
                    family.buy_date
                ):
                    raise ValueError("买入族到期日必须晚于买入日")

        date_index = {day: position for position, day in enumerate(dates)}
        first_available: dict[int, date] = {
            group_index: dates[0]
            for group_index, group in enumerate(groups)
            if group.initial_holding > 0
        }
        for (day, group_id), amount in data.passive_inflows.items():
            if amount <= 0:
                continue
            group_index = group_index_by_id[group_id]
            first_available[group_index] = min(
                first_available.get(group_index, day),
                day,
            )
        for family in families:
            for group_id in family.allocations:
                group_index = group_index_by_id[group_id]
                first_available[group_index] = min(
                    first_available.get(group_index, family.buy_date),
                    family.buy_date,
                )
        for group_index, group in enumerate(groups):
            if group_index in first_available:
                first_available[group_index] = max(
                    dates[0],
                    first_available[group_index],
                )

        family_inflows: dict[tuple[date, int], list[tuple[int, float]]] = {}
        family_allocations: dict[int, list[tuple[int, date, float]]] = {}
        for family_index, family in enumerate(families):
            for group_id, fraction in family.allocations.items():
                group_index = group_index_by_id[group_id]
                item = (family_index, float(fraction))
                family_inflows.setdefault(
                    (family.buy_date, group_index),
                    [],
                ).append(item)
                family_allocations.setdefault(group_index, []).append(
                    (family_index, family.buy_date, float(fraction))
                )
        passive_by_group: dict[int, list[tuple[date, float]]] = {}
        for (day, group_id), amount in data.passive_inflows.items():
            passive_by_group.setdefault(
                group_index_by_id[group_id],
                [],
            ).append((day, float(amount)))
        event_dates = {
            dates[0],
            *(data.trade_dates if data.trade_dates is not None else dates),
            *(day for day, _ in data.passive_inflows),
            *(family.buy_date for family in families),
            *(
                group.maturity_date
                for group in groups
                if group.maturity_date in date_index
            ),
        }

        buy_map: dict[tuple[int, int], int] = {}
        sell_map: dict[tuple[int, int], int] = {}
        holding_map: dict[tuple[int, int], int] = {}
        cash_map: dict[int, int] = {}
        topup_map: dict[int, int] = {}
        next_variable = 0
        for family_index, family in enumerate(families):
            buy_map[(date_index[family.buy_date], family_index)] = next_variable
            next_variable += 1
        for day_index, current in enumerate(dates):
            for group_index, group in enumerate(groups):
                first = first_available.get(group_index)
                if first is None or current < first or current >= group.maturity_date:
                    continue
                previous = holding_map.get((day_index - 1, group_index))
                if current not in event_dates and previous is not None:
                    holding_map[(day_index, group_index)] = previous
                    continue
                holding_map[(day_index, group_index)] = next_variable
                next_variable += 1
        for day_index in range(len(dates)):
            if day_index and dates[day_index] not in event_dates:
                cash_map[day_index] = cash_map[day_index - 1]
                continue
            cash_map[day_index] = next_variable
            next_variable += 1
            topup_map[day_index] = next_variable
            next_variable += 1
        index = VariableIndex(
            buy_map,
            sell_map,
            holding_map,
            cash_map,
            topup_map,
            next_variable,
        )
        c = np.zeros(index.size)
        bounds: list[tuple[float, float | None]] = [
            (0.0, None)
        ] * index.size
        scale = data.amount_scale
        trade_tiebreak = 1e-10 * scale
        for variable in index.buy_map.values():
            c[variable] = trade_tiebreak
        objective_constant = 0.0
        for family_index, family in enumerate(families):
            day_index = date_index[family.buy_date]
            if data.trade_dates is not None and family.buy_date not in data.trade_dates:
                bounds[index.buy(day_index, family_index)] = (0.0, 0.0)
        include_interest = data.objective_mode in (
            ObjectiveMode.COMPREHENSIVE_RETURN,
            ObjectiveMode.INTEREST_NON_INTEREST,
        )
        include_non_interest = data.objective_mode in (
            ObjectiveMode.COMPREHENSIVE_RETURN,
            ObjectiveMode.INTEREST_NON_INTEREST,
            ObjectiveMode.NON_INTEREST,
        )
        include_terminal_fv = data.objective_mode is ObjectiveMode.COMPREHENSIVE_RETURN
        for day_index, current in enumerate(dates):
            dr001 = float(data.dr001[current])
            for group_index, group in enumerate(groups):
                holding_index = index.holding_map.get(
                    (day_index, group_index)
                )
                if holding_index is None:
                    continue
                if include_interest:
                    c[holding_index] -= (
                        (group.buy_rate - dr001) / 360.0 * scale
                    )
                if group.sell_allowed and (
                    data.trade_dates is None or current in data.trade_dates
                ):
                    market = _market_for(data, group, current)
                    sale_pnl = (
                        (group.buy_rate - market)
                        * (group.maturity_date - current).days
                        / 360.0
                    )
                    sale_cost = trade_tiebreak
                    if include_non_interest:
                        sale_cost -= sale_pnl * scale
                    c[holding_index] -= sale_cost
                    previous = index.holding_map.get(
                        (day_index - 1, group_index)
                    )
                    if previous is not None:
                        c[previous] += sale_cost
                    else:
                        objective_constant += sale_cost * (
                            group.initial_holding / scale
                        )
                    passive = float(
                        data.passive_inflows.get(
                            (current, group.group_id),
                            0.0,
                        )
                    )
                    objective_constant += sale_cost * passive / scale
                    for family_index, fraction in family_inflows.get(
                        (current, group_index),
                        [],
                    ):
                        c[index.buy(day_index, family_index)] += (
                            sale_cost * fraction
                        )
            # Q005：正现金资金收益和对应负债成本抵消。
            topup_index = index.topup_map.get(day_index)
            if topup_index is not None:
                c[topup_index] = 1e-9 * scale

        terminal_index = len(dates) - 1
        terminal_date = dates[-1]
        if include_terminal_fv:
            for group_index, group in enumerate(groups):
                holding_index = index.holding_map.get(
                    (terminal_index, group_index)
                )
                if holding_index is None:
                    continue
                market = _market_for(data, group, terminal_date)
                terminal_pnl = (
                    (group.buy_rate - market)
                    * (group.maturity_date - terminal_date).days
                    / 360.0
                )
                c[holding_index] -= terminal_pnl * scale

        eq_rows: list[dict[int, float]] = []
        eq_rhs: list[float] = []
        eq_labels: list[str] = []
        relaxable_eq: list[bool] = []
        ub_rows: list[dict[int, float]] = []
        ub_rhs: list[float] = []
        ub_labels: list[str] = []
        relaxable_ub: list[bool] = []

        def add_eq(
            coefficients: dict[int, float],
            rhs: float,
            label: str,
            *,
            relaxable: bool = False,
        ) -> None:
            eq_rows.append(coefficients)
            eq_rhs.append(rhs)
            eq_labels.append(label)
            relaxable_eq.append(relaxable)

        def add_ub(
            coefficients: dict[int, float],
            rhs: float,
            label: str,
            *,
            relaxable: bool = False,
        ) -> None:
            ub_rows.append(coefficients)
            ub_rhs.append(rhs)
            ub_labels.append(label)
            relaxable_ub.append(relaxable)

        # 日终库存：同日被动/主动买入均先进入可售库存，卖出后余额计息。
        for day_index, current in enumerate(dates):
            for group_index, group in enumerate(groups):
                holding_index = index.holding_map.get(
                    (day_index, group_index)
                )
                if holding_index is None:
                    continue
                passive = (
                    float(
                        data.passive_inflows.get(
                            (current, group.group_id),
                            0.0,
                        )
                    )
                    / scale
                )
                previous = index.holding_map.get(
                    (day_index - 1, group_index)
                )
                if (
                    day_index > 0
                    and holding_index == previous
                    and not passive
                    and not family_inflows.get((current, group_index))
                ):
                    continue
                coefficients = {holding_index: 1.0}
                for family_index, fraction in family_inflows.get(
                    (current, group_index),
                    [],
                ):
                    coefficients[index.buy(day_index, family_index)] = (
                        -fraction
                    )
                initial = group.initial_holding / scale if day_index == 0 else 0
                if previous is not None:
                    coefficients[previous] = -1.0
                if group.sell_allowed and (
                    data.trade_dates is None or current in data.trade_dates
                ):
                    add_ub(
                        coefficients,
                        passive + initial,
                        "C8",
                    )
                else:
                    add_eq(
                        coefficients,
                        passive + initial,
                        "STATE",
                    )

        # 现金：卖出/到期流入，主动及被动买入流出，缺口由负债补足。
        for day_index, current in enumerate(dates):
            if day_index not in index.topup_map:
                continue
            coefficients = {
                index.cash(day_index): 1.0,
                index.liability_topup(day_index): -1.0,
            }
            rhs = data.initial_cash / scale if day_index == 0 else 0.0
            if day_index > 0:
                coefficients[index.cash(day_index - 1)] = -1.0
            for family_index in range(len(families)):
                buy_index = index.buy_map.get((day_index, family_index))
                if buy_index is not None:
                    coefficients[buy_index] = 1.0
            passive_outflow = 0.0
            for group_index, group in enumerate(groups):
                passive = float(
                    data.passive_inflows.get(
                        (current, group.group_id),
                        0.0,
                    )
                )
                passive_outflow += passive
                holding_index = index.holding_map.get(
                    (day_index, group_index)
                )
                if (
                    holding_index is not None
                    and group.sell_allowed
                    and (
                        data.trade_dates is None
                        or current in data.trade_dates
                    )
                ):
                    coefficients[holding_index] = (
                        coefficients.get(holding_index, 0.0) + 1.0
                    )
                    previous = index.holding_map.get(
                        (day_index - 1, group_index)
                    )
                    if previous is not None:
                        coefficients[previous] = (
                            coefficients.get(previous, 0.0) - 1.0
                        )
                    else:
                        rhs += group.initial_holding / scale
                    rhs += passive / scale
                    for family_index, fraction in family_inflows.get(
                        (current, group_index),
                        [],
                    ):
                        buy_index = index.buy(day_index, family_index)
                        coefficients[buy_index] = (
                            coefficients.get(buy_index, 0.0) - fraction
                        )
                if group.maturity_date == current:
                    if day_index == 0:
                        rhs += group.initial_holding / scale
                    else:
                        previous = index.holding_map.get(
                            (day_index - 1, group_index)
                        )
                        if previous is not None:
                            coefficients[previous] = -1.0
            rhs -= passive_outflow / scale
            add_eq(coefficients, rhs, f"CASH@{current}")

        def off_balance_terms(
            check_date: date,
            check_day_index: int,
        ) -> tuple[dict[int, float], float]:
            coefficients: dict[int, float] = {}
            fixed_rwa = 0.0
            for group_index, group in enumerate(groups):
                if check_date >= group.maturity_date:
                    continue
                holding_index = index.holding_map.get(
                    (check_day_index, group_index)
                )
                if holding_index is None:
                    continue
                weight = group.off_balance_rwa_weight
                coefficients[holding_index] = -weight
                fixed_available = group.initial_holding + sum(
                    amount
                    for inflow_date, amount in passive_by_group.get(
                        group_index,
                        (),
                    )
                    if inflow_date <= check_date
                )
                fixed_rwa += fixed_available * weight
                for family_index, buy_date, fraction in (
                    family_allocations.get(group_index, ())
                ):
                    if buy_date <= check_date:
                        buy_index = index.buy(
                            date_index[buy_date],
                            family_index,
                        )
                        coefficients[buy_index] = (
                            coefficients.get(buy_index, 0.0)
                            + weight * fraction
                        )
            return coefficients, fixed_rwa

        def sell_terms(
            current: date,
            day_index: int,
            group_index: int,
            group: LPGroup,
        ) -> tuple[dict[int, float], float]:
            holding_index = index.holding_map.get((day_index, group_index))
            if (
                holding_index is None
                or not group.sell_allowed
                or (
                    data.trade_dates is not None
                    and current not in data.trade_dates
                )
            ):
                return {}, 0.0
            coefficients: dict[int, float] = {holding_index: -1.0}
            fixed_available = 0.0
            previous = index.holding_map.get((day_index - 1, group_index))
            if previous is not None:
                coefficients[previous] = coefficients.get(previous, 0.0) + 1.0
            else:
                fixed_available += group.initial_holding
            fixed_available += float(
                data.passive_inflows.get((current, group.group_id), 0.0)
            )
            for family_index, fraction in family_inflows.get(
                (current, group_index),
                [],
            ):
                buy_index = index.buy(day_index, family_index)
                coefficients[buy_index] = (
                    coefficients.get(buy_index, 0.0) + fraction
                )
            return coefficients, fixed_available

        for day_index, current in enumerate(dates):
            limit = data.constraints.total_scale.get(current)
            if limit is None:
                raise ValueError(f"{current}缺少C1总规模上限")
            add_ub(
                {
                    **{
                        holding_index: 1.0
                        for group_index in range(len(groups))
                        if (
                            holding_index := index.holding_map.get(
                                (day_index, group_index)
                            )
                        ) is not None
                    },
                    index.cash(day_index): 1.0,
                },
                limit / scale,
                f"C1@{current}",
                relaxable=True,
            )
            if current in data.constraints.daily_buy_limit:
                add_ub(
                    {
                        buy_index: 1.0
                        for family_index in range(len(families))
                        if (
                            buy_index := index.buy_map.get(
                                (day_index, family_index)
                            )
                        ) is not None
                    },
                    data.constraints.daily_buy_limit[current] / scale,
                    f"C5@{current}",
                    relaxable=True,
                )
            if current in data.constraints.daily_sell_limit:
                coefficients: dict[int, float] = {}
                fixed_available = 0.0
                for group_index, group in enumerate(groups):
                    group_terms, group_fixed = sell_terms(
                        current,
                        day_index,
                        group_index,
                        group,
                    )
                    for variable, value in group_terms.items():
                        coefficients[variable] = (
                            coefficients.get(variable, 0.0) + value
                        )
                    fixed_available += group_fixed
                add_ub(
                    coefficients,
                    (
                        data.constraints.daily_sell_limit[current]
                        - fixed_available
                    )
                    / scale,
                    f"C6@{current}",
                    relaxable=True,
                )
            monthly_minimum = data.constraints.monthly_non_interest_minimum.get(current)
            if monthly_minimum is not None:
                coefficients: dict[int, float] = {}
                fixed_income = 0.0
                for income_day_index, income_day in enumerate(dates):
                    if (
                        income_day.year != current.year
                        or income_day.month != current.month
                        or income_day > current
                    ):
                        continue
                    for group_index, group in enumerate(groups):
                        group_terms, group_fixed = sell_terms(
                            income_day,
                            income_day_index,
                            group_index,
                            group,
                        )
                        if not group_terms and not group_fixed:
                            continue
                        market = _market_for(data, group, income_day)
                        pnl_ratio = (
                            (group.buy_rate - market)
                            * (group.maturity_date - income_day).days
                            / 360.0
                        )
                        fixed_income += group_fixed * pnl_ratio
                        for variable, value in group_terms.items():
                            coefficients[variable] = (
                                coefficients.get(variable, 0.0)
                                - value * pnl_ratio
                            )
                add_ub(
                    coefficients,
                    -(monthly_minimum - fixed_income) / scale,
                    f"C10_NON_INTEREST_MIN@{current}",
                    relaxable=True,
                )
            if current in data.constraints.month_end_balance:
                add_eq(
                    {
                        holding_index: 1.0
                        for group_index in range(len(groups))
                        if (
                            holding_index := index.holding_map.get(
                                (day_index, group_index)
                            )
                        ) is not None
                    },
                    data.constraints.month_end_balance[current] / scale,
                    f"C2@{current}",
                    relaxable=True,
                )
            if current in data.constraints.on_balance_rwa_limit:
                add_ub(
                    {
                        holding_index: group.on_balance_rwa_weight
                        for group_index, group in enumerate(groups)
                        if (
                            holding_index := index.holding_map.get(
                                (day_index, group_index)
                            )
                        ) is not None
                    },
                    data.constraints.on_balance_rwa_limit[current] / scale,
                    f"C3@{current}",
                    relaxable=True,
                )
            if current in data.constraints.key_sector_minimum:
                add_ub(
                    {
                        holding_index: -1.0
                        for group_index, group in enumerate(groups)
                        if group.is_key_sector
                        and (
                            holding_index := index.holding_map.get(
                                (day_index, group_index)
                            )
                        ) is not None
                    },
                    -data.constraints.key_sector_minimum[current] / scale,
                    f"C7@{current}",
                    relaxable=True,
                )
            if current in data.constraints.off_balance_rwa_limit:
                coefficients, fixed_rwa = off_balance_terms(
                    current,
                    day_index,
                )
                initial_rwa = float(
                    data.initial_off_balance_rwa.get(current, 0.0)
                )
                add_ub(
                    coefficients,
                    (
                        data.constraints.off_balance_rwa_limit[current]
                        - initial_rwa
                        - fixed_rwa
                    )
                    / scale,
                    f"C4@{current}",
                    relaxable=True,
                )
            if current in data.constraints.total_rwa_limit:
                coefficients: dict[int, float] = {
                    holding_index: group.on_balance_rwa_weight
                    for group_index, group in enumerate(groups)
                    if (
                        holding_index := index.holding_map.get(
                            (day_index, group_index)
                        )
                        ) is not None
                }
                off_coefficients, fixed_rwa = off_balance_terms(
                    current,
                    day_index,
                )
                for variable, value in off_coefficients.items():
                    coefficients[variable] = (
                        coefficients.get(variable, 0.0) + value
                    )
                initial_rwa = float(
                    data.initial_off_balance_rwa.get(current, 0.0)
                )
                add_ub(
                    coefficients,
                    (
                        data.constraints.total_rwa_limit[current]
                        - initial_rwa
                        - fixed_rwa
                    )
                    / scale,
                    f"C3+C4@{current}",
                    relaxable=True,
                )

        compact_index = VariableIndex(
            buy_map=index.buy_map,
            sell_map=index.sell_map,
            holding_map=GridVariableMap.from_mapping(
                index.holding_map,
                (len(dates), len(groups)),
            ),
            cash_map=index.cash_map,
            topup_map=index.topup_map,
            size=index.size,
        )
        return LPModel(
            c=c,
            a_eq=self._to_sparse(eq_rows, index.size),
            b_eq=np.asarray(eq_rhs),
            a_ub=self._to_sparse(ub_rows, index.size),
            b_ub=np.asarray(ub_rhs),
            bounds=bounds,
            index=compact_index,
            input_data=data,
            eq_labels=eq_labels,
            ub_labels=ub_labels,
            relaxable_eq=relaxable_eq,
            relaxable_ub=relaxable_ub,
            objective_constant=objective_constant,
        )

    @staticmethod
    def _to_sparse(
        rows: list[dict[int, float]],
        n_columns: int,
    ) -> csr_matrix:
        row_indices = array("i")
        column_indices = array("i")
        values = array("d")
        for row_index, coefficients in enumerate(rows):
            nonzero = [
                (column, value)
                for column, value in coefficients.items()
                if value
            ]
            row_indices.extend(repeat(row_index, len(nonzero)))
            column_indices.extend(column for column, _ in nonzero)
            values.extend(value for _, value in nonzero)
        return csr_matrix(
            (
                np.frombuffer(values, dtype=np.float64),
                (
                    np.frombuffer(row_indices, dtype=np.int32),
                    np.frombuffer(column_indices, dtype=np.int32),
                ),
            ),
            shape=(len(rows), n_columns),
        )


class LPSolver:
    def __init__(
        self,
        *,
        method: str = "highs",
        options: Mapping[str, object] | None = None,
    ):
        self.method = method
        self.options = dict(options or {})

    def solve(self, model: LPModel) -> LPSolution:
        gc.collect()
        result = (
            self._solve_mindopt(model)
            if self.method == "mindopt"
            else
            self._solve_low_memory(model)
            if model.index.size >= 1_000_000
            else linprog(
                model.c,
                A_ub=model.a_ub,
                b_ub=model.b_ub,
                A_eq=model.a_eq,
                b_eq=model.b_eq,
                bounds=model.bounds,
                method=self.method,
                options=self.options,
            )
        )
        if result.success:
            return self._extract(
                model,
                result.x,
                -float(result.fun + model.objective_constant),
                result=result,
            )
        if self.method == "mindopt" or os.environ.get("BILL_SKIP_DIAGNOSTICS_ON_FAIL") == "1":
            return LPSolution(
                success=False,
                status=int(result.status),
                message=str(result.message),
                objective=None,
                buys={},
                sells={},
                holdings={},
                cash={},
            )
        if model.index.size >= 1_000_000:
            return LPSolution(
                success=False,
                status=int(result.status),
                message=str(result.message),
                objective=None,
                buys={},
                sells={},
                holdings={},
                cash={},
            )
        diagnostic = self._diagnose(model)
        return LPSolution(
            success=False,
            status=int(result.status),
            message=str(result.message),
            objective=None,
            buys={},
            sells={},
            holdings={},
            cash={},
            relaxations=diagnostic[0],
            emergency_buys=diagnostic[1],
            emergency_sells=diagnostic[2],
        )

    def _solve_mindopt(self, model: LPModel) -> OptimizeResult:
        """Solve through MindOpt CLI using the same MPS model."""

        executable = Path(
            str(
                self.options.get(
                    "mindopt_executable",
                    os.environ.get(
                        "MINDOPT_EXECUTABLE",
                        r"D:\Program Files (x86)\mindopt\2.3.0\win64-x86\bin\mindopt.exe",
                    ),
                )
            )
        )
        if not executable.exists():
            return OptimizeResult(
                success=False,
                status=127,
                message=f"MindOpt executable not found: {executable}",
            )

        try:
            import highspy
        except Exception as exc:  # pragma: no cover - environment dependent
            return OptimizeResult(
                success=False,
                status=127,
                message=f"highspy is required to export MPS: {exc}",
            )

        timeout = float(
            self.options.get(
                "mindopt_timeout",
                self.options.get("time_limit", os.environ.get("MINDOPT_MAX_TIME", 3600)),
            )
        )
        threads = int(
            self.options.get("mindopt_threads", os.environ.get("MINDOPT_THREADS", 16))
        )
        method = int(self.options.get("mindopt_method", os.environ.get("MINDOPT_METHOD", 2)))

        with tempfile.TemporaryDirectory(prefix="bill_mindopt_") as folder:
            mps_path = Path(folder) / "model.mps"
            sol_path = mps_path.with_suffix(".sol")
            write_status = self._write_highs_mps(model, mps_path, highspy)
            if not mps_path.exists():
                return OptimizeResult(
                    success=False,
                    status=1,
                    message=f"MindOpt MPS export failed: {write_status}",
                )

            env = os.environ.copy()
            env.setdefault("MINDOPT_LICENSE_PATH", r"D:\Program Files (x86)\mindopt")
            extra_params = str(os.environ.get("MINDOPT_EXTRA_PARAMS", "")).split()
            extra_names = {
                param.split("=", 1)[0].strip().lower()
                for param in extra_params
            }
            default_params = []
            if "solutiontarget" not in extra_names:
                default_params.append("SolutionTarget=1")
            command = [
                str(executable),
                str(mps_path),
                f"MaxTime={timeout}",
                f"NumThreads={threads}",
                f"Method={method}",
                *default_params,
                *extra_params,
                "LogToConsole=0",
                "--enable_file_output",
            ]
            try:
                completed = subprocess.run(
                    command,
                    cwd=folder,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=timeout + 300,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return OptimizeResult(
                    success=False,
                    status=1,
                    message=f"MindOpt timed out after {timeout:.0f}s",
                )
            if completed.returncode != 0 or not sol_path.exists():
                message = (completed.stdout + "\n" + completed.stderr).strip()
                return OptimizeResult(
                    success=False,
                    status=completed.returncode or 1,
                    message=message[-1000:] or "MindOpt did not produce a solution",
                )

            try:
                values, objective, problem_status = self._read_mindopt_solution(
                    sol_path,
                    model.index.size,
                )
            except ValueError as exc:
                return OptimizeResult(success=False, status=1, message=str(exc))
            if problem_status != "OPTIMAL":
                return OptimizeResult(
                    success=False,
                    status=1,
                    message=f"MindOpt status: {problem_status}",
                    x=values,
                    fun=objective,
                )

        ub_residual = model.b_ub - model.a_ub @ values
        eq_residual = model.b_eq - model.a_eq @ values
        return OptimizeResult(
            x=values,
            fun=float(model.c @ values if objective is None else objective),
            status=0,
            success=True,
            message="MindOpt optimal",
            ineqlin=OptimizeResult(
                residual=np.asarray(ub_residual),
                marginals=np.zeros(model.a_ub.shape[0]),
            ),
            eqlin=OptimizeResult(
                residual=np.asarray(eq_residual),
                marginals=np.zeros(model.a_eq.shape[0]),
            ),
        )

    @staticmethod
    def _write_highs_mps(model: LPModel, path: Path, highspy) -> object:
        n_ub = model.a_ub.shape[0]
        matrix = csc_array(vstack((model.a_ub, model.a_eq)))
        inf = 1e30

        lp = highspy.HighsLp()
        lp.num_col_ = model.index.size
        lp.num_row_ = matrix.shape[0]
        lp.col_cost_ = model.c
        lp.col_lower_ = np.array(
            [bound[0] if bound[0] is not None else -inf for bound in model.bounds]
        )
        lp.col_upper_ = np.array(
            [bound[1] if bound[1] is not None else inf for bound in model.bounds]
        )
        lp.row_lower_ = np.concatenate((np.full(n_ub, -inf), model.b_eq))
        lp.row_upper_ = np.concatenate((model.b_ub, model.b_eq))
        lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
        lp.a_matrix_.num_col_ = model.index.size
        lp.a_matrix_.num_row_ = matrix.shape[0]
        lp.a_matrix_.start_ = matrix.indptr
        lp.a_matrix_.index_ = matrix.indices
        lp.a_matrix_.value_ = matrix.data

        highs = highspy.Highs()
        highs.setOptionValue("output_flag", False)
        highs.passModel(lp)
        return highs.writeModel(str(path))

    @staticmethod
    def _read_mindopt_solution(
        path: Path,
        size: int,
    ) -> tuple[np.ndarray, float | None, str]:
        values = np.zeros(size, dtype=float)
        objective: float | None = None
        problem_status = "UNKNOWN"
        in_variables = False
        with path.open(encoding="utf-8") as file:
            for line in file:
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith("PRIMAL OBJECTIVE"):
                    objective = float(stripped.split(":", 1)[1])
                    continue
                if stripped.startswith("PROBLEM STATUS"):
                    problem_status = stripped.split(":", 1)[1].strip()
                    continue
                if stripped == "VARIABLES":
                    in_variables = True
                    continue
                if stripped == "CONSTRAINTS":
                    break
                if not in_variables:
                    continue
                name, value = stripped.split()[:2]
                if not name.startswith("c"):
                    continue
                index = int(name[1:])
                if 0 <= index < size:
                    values[index] = float(value)
        return values, objective, problem_status

    def _solve_low_memory(self, model: LPModel) -> OptimizeResult:
        """Call SciPy's bundled HiGHS once after releasing duplicate matrices."""

        from scipy.optimize._highspy._core import HighsModelStatus
        from scipy.optimize._highspy._highs_wrapper import _highs_wrapper
        from scipy.optimize._linprog_highs import (
            _highs_to_scipy_status_message,
            _replace_inf,
        )

        n_ub = model.a_ub.shape[0]
        a_matrix = csc_array(vstack((model.a_ub, model.a_eq)))
        lhs = np.concatenate(
            (np.full(n_ub, -np.inf), model.b_eq)
        )
        rhs = np.concatenate((model.b_ub, model.b_eq))
        lower = np.fromiter(
            (
                -np.inf if bound[0] is None else bound[0]
                for bound in model.bounds
            ),
            dtype=float,
            count=len(model.bounds),
        )
        upper = np.fromiter(
            (
                np.inf if bound[1] is None else bound[1]
                for bound in model.bounds
            ),
            dtype=float,
            count=len(model.bounds),
        )
        model.a_ub = csr_matrix((0, model.index.size))
        model.a_eq = csr_matrix((0, model.index.size))
        gc.collect()
        solver = {
            "highs-ipm": "ipm",
            "highs-ds": "simplex",
        }.get(self.method)
        raw = _highs_wrapper(
            model.c,
            a_matrix.indptr,
            a_matrix.indices,
            a_matrix.data,
            _replace_inf(lhs),
            _replace_inf(rhs),
            _replace_inf(lower),
            _replace_inf(upper),
            np.empty(0, dtype=np.uint8),
            {
                "presolve": self.options.get("presolve", True),
                "solver": solver,
                "log_to_console": False,
                "output_flag": False,
            },
        )
        status, message = _highs_to_scipy_status_message(
            raw.get("status"),
            raw.get("message"),
        )
        slack = raw.get("slack")
        multipliers = raw.get("lambda")
        return OptimizeResult(
            x=raw.get("x"),
            fun=raw.get("fun"),
            status=status,
            success=raw.get("status") == HighsModelStatus.kOptimal,
            message=message,
            ineqlin=OptimizeResult(
                residual=(
                    None if slack is None else np.asarray(slack[:n_ub])
                ),
                marginals=(
                    None
                    if multipliers is None
                    else np.asarray(multipliers[:n_ub])
                ),
            ),
            eqlin=OptimizeResult(
                residual=(
                    None if slack is None else np.asarray(slack[n_ub:])
                ),
                marginals=(
                    None
                    if multipliers is None
                    else np.asarray(multipliers[n_ub:])
                ),
            ),
        )

    def _diagnose(
        self,
        model: LPModel,
    ) -> tuple[
        dict[str, float],
        Mapping[tuple[date, str], float],
        Mapping[tuple[date, str], float],
    ]:
        n_original = model.index.size
        ub_slacks = {
            row: column
            for column, row in enumerate(
                i for i, relaxable in enumerate(model.relaxable_ub)
                if relaxable
            )
        }
        eq_rows = [
            i for i, relaxable in enumerate(model.relaxable_eq) if relaxable
        ]
        n_extra = len(ub_slacks) + 2 * len(eq_rows)
        if n_extra == 0:
            return {}, {}, {}

        ub_extra = lil_matrix((model.a_ub.shape[0], n_extra))
        for offset, row in enumerate(ub_slacks):
            ub_extra[row, offset] = -1.0
        eq_extra = lil_matrix((model.a_eq.shape[0], n_extra))
        eq_offsets: dict[int, tuple[int, int]] = {}
        base = len(ub_slacks)
        for position, row in enumerate(eq_rows):
            negative = base + 2 * position
            positive = negative + 1
            eq_extra[row, negative] = -1.0
            eq_extra[row, positive] = 1.0
            eq_offsets[row] = (negative, positive)

        objective = np.zeros(n_original + n_extra)
        objective[n_original:] = 1.0
        result = linprog(
            objective,
            A_ub=hstack([model.a_ub, ub_extra]).tocsr(),
            b_ub=model.b_ub,
            A_eq=hstack([model.a_eq, eq_extra]).tocsr(),
            b_eq=model.b_eq,
            bounds=model.bounds + [(0.0, None)] * n_extra,
            method="highs",
        )
        if not result.success:
            return {}, {}, {}
        scale = model.input_data.amount_scale
        relaxations: dict[str, float] = {}
        for offset, row in enumerate(ub_slacks):
            amount = float(result.x[n_original + offset]) * scale
            if amount > 0.005:
                relaxations[model.ub_labels[row]] = amount
        for row, (negative, positive) in eq_offsets.items():
            down = float(result.x[n_original + negative]) * scale
            up = float(result.x[n_original + positive]) * scale
            if down > 0.005:
                relaxations[f"{model.eq_labels[row]}:下调"] = down
            if up > 0.005:
                relaxations[f"{model.eq_labels[row]}:上调"] = up
        emergency = self._extract(model, result.x[:n_original], None)
        return relaxations, emergency.buys, emergency.sells

    @staticmethod
    def _extract(
        model: LPModel,
        values: np.ndarray,
        objective: float | None,
        *,
        result: OptimizeResult | None = None,
    ) -> LPSolution:
        scale = model.input_data.amount_scale
        dates = list(model.input_data.dates)
        groups = list(model.input_data.groups)
        families = list(model.input_data.buy_families)
        buys: dict[tuple[date, str], float] = {}
        sells: dict[tuple[date, str], float] = {}
        holdings: dict[tuple[date, str], float] = {}
        cash: dict[date, float] = {}
        margins: dict[str, float] = {}
        shadows: dict[str, float] = {}
        family_inflows: dict[tuple[date, str], list[tuple[str, float]]] = {}
        for family in families:
            for group_id, fraction in family.allocations.items():
                family_inflows.setdefault(
                    (family.buy_date, group_id),
                    [],
                ).append((family.family_id, float(fraction)))
        if result is not None:
            for row, label in enumerate(model.ub_labels):
                if not label.startswith("C") or label == "C8":
                    continue
                margins[label] = float(result.ineqlin.residual[row]) * scale
                shadows[label] = (
                    -float(result.ineqlin.marginals[row]) / scale
                )
            for row, label in enumerate(model.eq_labels):
                if not label.startswith("C2"):
                    continue
                margins[label] = 0.0
                shadows[label] = (
                    -float(result.eqlin.marginals[row]) / scale
                )
        for day_index, current in enumerate(dates):
            cash[current] = float(values[model.index.cash(day_index)]) * scale
            for family_index, family in enumerate(families):
                variable = model.index.buy_map.get((day_index, family_index))
                buys[(current, family.family_id)] = (
                    float(values[variable]) * scale
                    if variable is not None
                    else 0.0
                )
            for group_index, group in enumerate(groups):
                holding_variable = model.index.holding_map.get(
                    (day_index, group_index)
                )
                holdings[(current, group.group_id)] = (
                    float(values[holding_variable]) * scale
                    if holding_variable is not None
                    else 0.0
                )

        for day_index, current in enumerate(dates):
            for group_index, group in enumerate(groups):
                key = (current, group.group_id)
                holding_variable = model.index.holding_map.get(
                    (day_index, group_index)
                )
                if (
                    holding_variable is None
                    or not group.sell_allowed
                    or (
                        model.input_data.trade_dates is not None
                        and current not in model.input_data.trade_dates
                    )
                ):
                    sells[key] = 0.0
                    continue
                available = (
                    group.initial_holding
                    if day_index == 0
                    else holdings[(dates[day_index - 1], group.group_id)]
                )
                available += float(
                    model.input_data.passive_inflows.get(key, 0.0)
                )
                for family_id, fraction in family_inflows.get(key, ()):
                    available += buys[(current, family_id)] * fraction
                sells[key] = max(0.0, available - holdings[key])
        return LPSolution(
            success=True,
            status=0,
            message="Optimization terminated successfully.",
            objective=objective,
            buys=buys,
            sells=sells,
            holdings=holdings,
            cash=cash,
            constraint_margins=margins,
            shadow_prices=shadows,
        )
