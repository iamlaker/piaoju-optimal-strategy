"""运行参数持久化及逐日/月末/季末约束调度。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Mapping

from .db import BillDatabase
from .domain import ObjectiveMode
from .lp import ConstraintSchedule
from .scorer import ScoreWeights


DEFAULT_MONTH_END_BALANCE_SCHEDULE = {
    date(2025, 1, 31): 36_110_000_000.0,
    date(2025, 2, 28): 35_830_000_000.0,
    date(2025, 3, 31): 30_710_000_000.0,
    date(2025, 4, 30): 28_020_000_000.0,
    date(2025, 5, 31): 23_670_000_000.0,
    date(2025, 6, 30): 22_440_000_000.0,
}


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    start_date: date = date(2024, 12, 31)
    horizon_days: int = 180
    evaluation_end: date | None = date(2025, 6, 30)
    total_scale: float = 650_000_000_000.0
    month_end_balance: float | None = None
    month_end_balance_schedule: Mapping[date, float] = field(
        default_factory=lambda: dict(DEFAULT_MONTH_END_BALANCE_SCHEDULE),
    )
    monthly_non_interest_minimum_schedule: Mapping[date, float] = field(
        default_factory=dict,
    )
    objective_mode: ObjectiveMode = ObjectiveMode.COMPREHENSIVE_RETURN
    on_balance_rwa_limit: float | None = None
    off_balance_rwa_limit: float | None = None
    total_rwa_limit: float | None = None
    daily_buy_limit: float = 5_000_000_000.0
    daily_sell_limit: float = 2_000_000_000.0
    key_sector_minimum: float | None = None
    spread_weight: float = 1.0
    remaining_term_weight: float = 1.0
    rwa_penalty_weight: float = 1.0

    @property
    def score_weights(self) -> ScoreWeights:
        return ScoreWeights(
            spread=self.spread_weight,
            tenor=self.remaining_term_weight,
            rwa=self.rwa_penalty_weight,
        )


_FIELDS = {
    "start_date": "date",
    "horizon_days": "day",
    "evaluation_end": "date",
    "objective_mode": "enum",
    "total_scale": "yuan",
    "month_end_balance": "yuan",
    "on_balance_rwa_limit": "yuan",
    "off_balance_rwa_limit": "yuan",
    "total_rwa_limit": "yuan",
    "daily_buy_limit": "yuan",
    "daily_sell_limit": "yuan",
    "key_sector_minimum": "yuan",
    "spread_weight": "ratio",
    "remaining_term_weight": "ratio",
    "rwa_penalty_weight": "ratio",
}


def save_runtime_config(
    database: BillDatabase,
    config: RuntimeConfig,
) -> None:
    """以全局生效参数写入constraints表；空值表示不启用该约束。"""

    _validate(config)
    database.initialize()
    connection = database.connect()
    try:
        with connection:
            connection.executemany(
                """
                DELETE FROM constraints
                WHERE name=? AND effective_from='' AND effective_to=''
                """,
                [(name,) for name in _FIELDS],
            )
            connection.execute(
                """
                DELETE FROM constraints
                WHERE name='month_end_balance'
                  AND effective_from!=''
                """
            )
            connection.execute(
                """
                DELETE FROM constraints
                WHERE name='monthly_non_interest_minimum'
                  AND effective_from!=''
                """
            )
            rows = []
            for name, unit in _FIELDS.items():
                value = getattr(config, name)
                if value is None:
                    continue
                if name in {
                    "month_end_balance_schedule",
                    "monthly_non_interest_minimum_schedule",
                }:
                    continue
                stored = value.toordinal() if isinstance(value, date) else value
                if name == "objective_mode":
                    stored = _objective_mode_to_code(value)
                rows.append((name, "", "", float(stored), unit))
            rows.extend(
                (
                    "month_end_balance",
                    day.isoformat(),
                    day.isoformat(),
                    float(value),
                    "yuan",
                )
                for day, value in sorted(
                    config.month_end_balance_schedule.items()
                )
            )
            rows.extend(
                (
                    "monthly_non_interest_minimum",
                    day.isoformat(),
                    day.isoformat(),
                    float(value),
                    "yuan",
                )
                for day, value in sorted(
                    config.monthly_non_interest_minimum_schedule.items()
                )
            )
            connection.executemany(
                """
                INSERT INTO constraints(
                    name, effective_from, effective_to, value, unit
                ) VALUES(?,?,?,?,?)
                """,
                rows,
            )
    finally:
        connection.close()


def load_runtime_config(database: BillDatabase) -> RuntimeConfig:
    database.initialize()
    connection = database.connect()
    try:
        rows = connection.execute(
            """
            SELECT name, effective_from, effective_to, value
            FROM constraints
            """
        ).fetchall()
    finally:
        connection.close()
    if not rows:
        return RuntimeConfig()
    values = {
        row["name"]: float(row["value"])
        for row in rows
        if row["name"] in _FIELDS
        and row["effective_from"] == ""
        and row["effective_to"] == ""
    }
    schedule = {
        date.fromisoformat(row["effective_from"]): float(row["value"])
        for row in rows
        if row["name"] == "month_end_balance"
        and row["effective_from"]
        and row["effective_from"] == row["effective_to"]
    }
    non_interest_schedule = {
        date.fromisoformat(row["effective_from"]): float(row["value"])
        for row in rows
        if row["name"] == "monthly_non_interest_minimum"
        and row["effective_from"]
        and row["effective_from"] == row["effective_to"]
    }
    if "horizon_days" in values:
        values["horizon_days"] = int(values["horizon_days"])
    if "start_date" in values:
        values["start_date"] = date.fromordinal(
            int(values["start_date"])
        )
    if "evaluation_end" in values:
        values["evaluation_end"] = date.fromordinal(
            int(values["evaluation_end"])
        )
    if "objective_mode" in values:
        values["objective_mode"] = _objective_mode_from_code(
            values["objective_mode"]
        )
    values["month_end_balance_schedule"] = schedule
    values["monthly_non_interest_minimum_schedule"] = non_interest_schedule
    config = RuntimeConfig(**values)
    _validate(config)
    return config


def build_constraint_schedule(
    config: RuntimeConfig,
    decision_date: date,
    horizon_days: int | None = None,
    evaluation_end: date | None = None,
) -> ConstraintSchedule:
    """把全局参数投影到当前滚动窗口的正确检查日期。"""

    _validate(config)
    end = evaluation_end or config.evaluation_end
    horizon = (
        (end - decision_date).days + 1
        if end is not None
        else (horizon_days or config.horizon_days)
    )
    if horizon <= 0:
        raise ValueError("评价截止日不得早于决策日")
    dates = [
        decision_date + timedelta(days=offset)
        for offset in range(horizon)
    ]
    month_ends = [day for day in dates if _is_month_end(day)]
    quarter_ends = [day for day in dates if _is_quarter_end(day)]
    return ConstraintSchedule(
        total_scale={day: config.total_scale for day in dates},
        month_end_balance={
            day: (
                config.month_end_balance_schedule[day]
                if day in config.month_end_balance_schedule
                else config.month_end_balance
            )
            for day in month_ends
            if day in config.month_end_balance_schedule
            or config.month_end_balance is not None
        },
        on_balance_rwa_limit=(
            {day: config.on_balance_rwa_limit for day in quarter_ends}
            if config.on_balance_rwa_limit is not None
            else {}
        ),
        off_balance_rwa_limit=(
            {day: config.off_balance_rwa_limit for day in quarter_ends}
            if config.off_balance_rwa_limit is not None
            else {}
        ),
        total_rwa_limit=(
            {day: config.total_rwa_limit for day in quarter_ends}
            if config.total_rwa_limit is not None
            else {}
        ),
        daily_buy_limit={day: config.daily_buy_limit for day in dates},
        daily_sell_limit={day: config.daily_sell_limit for day in dates},
        key_sector_minimum=(
            {day: config.key_sector_minimum for day in quarter_ends}
            if config.key_sector_minimum is not None
            else {}
        ),
        monthly_non_interest_minimum={
            day: config.monthly_non_interest_minimum_schedule[day]
            for day in month_ends
            if day in config.monthly_non_interest_minimum_schedule
        },
    )


def _is_month_end(day: date) -> bool:
    return (day + timedelta(days=1)).month != day.month


def _is_quarter_end(day: date) -> bool:
    return _is_month_end(day) and day.month in (3, 6, 9, 12)


def _validate(config: RuntimeConfig) -> None:
    _objective_mode_to_code(config.objective_mode)
    if config.horizon_days <= 0:
        raise ValueError("滚动窗口必须大于0")
    if (
        config.evaluation_end is not None
        and config.evaluation_end < config.start_date
    ):
        raise ValueError("收益评价截止日不得早于起始日期")
    required_nonnegative = (
        "total_scale",
        "daily_buy_limit",
        "daily_sell_limit",
        "spread_weight",
        "remaining_term_weight",
        "rwa_penalty_weight",
    )
    optional_nonnegative = (
        "month_end_balance",
        "on_balance_rwa_limit",
        "off_balance_rwa_limit",
        "total_rwa_limit",
        "key_sector_minimum",
    )
    for name in required_nonnegative:
        if getattr(config, name) < 0:
            raise ValueError(f"{name}不得为负")
    for name in optional_nonnegative:
        value = getattr(config, name)
        if value is not None and value < 0:
            raise ValueError(f"{name}不得为负")
    for day, value in config.month_end_balance_schedule.items():
        if value < 0:
            raise ValueError(f"{day}月末余额目标不得为负")
    for day, value in config.monthly_non_interest_minimum_schedule.items():
        if value < 0:
            raise ValueError(f"{day}非息收入最小值不得为负")


def _objective_mode_to_code(value: ObjectiveMode | str) -> int:
    mode = ObjectiveMode(value)
    return {
        ObjectiveMode.COMPREHENSIVE_RETURN: 0,
        ObjectiveMode.INTEREST_NON_INTEREST: 1,
        ObjectiveMode.NON_INTEREST: 2,
    }[mode]


def _objective_mode_from_code(value: float) -> ObjectiveMode:
    code = int(value)
    mapping = {
        0: ObjectiveMode.COMPREHENSIVE_RETURN,
        1: ObjectiveMode.INTEREST_NON_INTEREST,
        2: ObjectiveMode.NON_INTEREST,
    }
    if code not in mapping:
        raise ValueError(f"未知目标函数模式编码: {value}")
    return mapping[code]
