"""领域常量与纯业务公式。

该模块不依赖数据库和求解器，供优化器与独立重算器分别调用同一组
不可争议的常量；重算器仍会独立实现状态转移，避免共享系统性错误。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import IntEnum, StrEnum


class BillType(StrEnum):
    SILVER = "silver"
    COMMERCIAL = "commercial"


class Source(StrEnum):
    DIRECT = "direct"
    TRANSFER = "transfer"


class LifecycleStatus(StrEnum):
    HOLDING = "holding"
    SOLD_OUTSTANDING = "sold_outstanding"
    MATURED_HELD = "matured_held"
    MATURED_AFTER_SALE = "matured_after_sale"


class ObjectiveMode(StrEnum):
    COMPREHENSIVE_RETURN = "comprehensive_return"
    INTEREST_NON_INTEREST = "interest_non_interest"
    NON_INTEREST = "non_interest"


class ProjectCode(IntEnum):
    """有效项目编码。

    用户已确认不存在12606；12506为直贴商票。
    """

    DIRECT_SILVER_12501 = 12501
    DIRECT_COMMERCIAL_12502 = 12502
    DIRECT_SILVER_12505 = 12505
    DIRECT_COMMERCIAL_12506 = 12506
    TRANSFER_SILVER_12601 = 12601
    TRANSFER_COMMERCIAL_12602 = 12602


@dataclass(frozen=True, slots=True)
class ProjectClassification:
    source: Source
    bill_type: BillType
    active_buy: bool


PROJECT_CLASSIFICATION: dict[int, ProjectClassification] = {
    12501: ProjectClassification(Source.DIRECT, BillType.SILVER, False),
    12502: ProjectClassification(Source.DIRECT, BillType.COMMERCIAL, False),
    12505: ProjectClassification(Source.DIRECT, BillType.SILVER, False),
    12506: ProjectClassification(Source.DIRECT, BillType.COMMERCIAL, False),
    12601: ProjectClassification(Source.TRANSFER, BillType.SILVER, True),
    12602: ProjectClassification(Source.TRANSFER, BillType.COMMERCIAL, False),
}

ON_BALANCE_RWA: dict[tuple[Source, BillType], float] = {
    (Source.DIRECT, BillType.SILVER): 0.40,
    (Source.DIRECT, BillType.COMMERCIAL): 1.00,
    (Source.TRANSFER, BillType.SILVER): 0.40,
    (Source.TRANSFER, BillType.COMMERCIAL): 0.40,
}

OFF_BALANCE_RWA: dict[tuple[Source, BillType], float] = {
    (Source.DIRECT, BillType.SILVER): 0.40,
    (Source.DIRECT, BillType.COMMERCIAL): 1.00,
    (Source.TRANSFER, BillType.SILVER): 0.08,
    (Source.TRANSFER, BillType.COMMERCIAL): 0.40,
}

OFF_BALANCE_CCF: dict[tuple[Source, BillType], float] = {
    (Source.DIRECT, BillType.SILVER): 1.00,
    (Source.DIRECT, BillType.COMMERCIAL): 1.00,
    (Source.TRANSFER, BillType.SILVER): 0.20,
    (Source.TRANSFER, BillType.COMMERCIAL): 1.00,
}

COMMERCIAL_MARKET_RATE_SPREAD = 0.0020  # 20bp


def default_bill_weight(source: Source, bill_type: BillType) -> float:
    """Compatibility fallback for rows loaded before bill-level weights existed."""

    return ON_BALANCE_RWA[(source, bill_type)]


def on_balance_rwa_ratio(bill_weight: float) -> float:
    return max(0.0, float(bill_weight))


def off_balance_rwa_ratio(
    source: Source,
    bill_type: BillType,
    bill_weight: float,
) -> float:
    return OFF_BALANCE_CCF[(source, bill_type)] * on_balance_rwa_ratio(
        bill_weight
    )


def market_rate_for_bill_type(
    base_silver_rate: float,
    bill_type: BillType,
) -> float:
    if bill_type is BillType.COMMERCIAL:
        return float(base_silver_rate) + COMMERCIAL_MARKET_RATE_SPREAD
    return float(base_silver_rate)


@dataclass(frozen=True, slots=True)
class Bill:
    bill_id: str
    project_code: int
    source: Source
    bill_type: BillType
    face_value: float
    remaining_face_value: float
    buy_rate: float
    buy_date: date
    issue_date: date | None
    contractual_maturity_date: date
    adjusted_maturity_date: date
    is_key_sector: bool = False
    bill_weight: float | None = None
    initial_fair_value_change: float = 0.0
    status: LifecycleStatus = LifecycleStatus.HOLDING

    def __post_init__(self) -> None:
        if self.project_code not in PROJECT_CLASSIFICATION:
            raise ValueError(f"未知项目编码: {self.project_code}")
        expected = PROJECT_CLASSIFICATION[self.project_code]
        if (self.source, self.bill_type) != (
            expected.source,
            expected.bill_type,
        ):
            raise ValueError("项目编码与来源/票据类型不一致")
        if self.face_value <= 0:
            raise ValueError("票面金额必须大于0")
        if not 0 <= self.remaining_face_value <= self.face_value:
            raise ValueError("剩余面值必须位于[0, 票面金额]")
        if self.buy_rate < 0:
            raise ValueError("买入利率不得为负")
        if self.bill_weight is not None and self.bill_weight < 0:
            raise ValueError("票据权重不得为负")
        if self.adjusted_maturity_date < self.contractual_maturity_date:
            raise ValueError("调整后到期日不得早于票面到期日")
        if self.buy_date >= self.adjusted_maturity_date:
            raise ValueError("买入日必须早于实际到期日")


def interest_income(face_value: float, buy_rate: float, days: int = 1) -> float:
    """逐日利息收入；利率使用小数形式。"""

    if days < 0:
        raise ValueError("计息天数不得为负")
    return face_value * buy_rate * days / 360.0


def non_interest_income(
    face_value: float,
    buy_rate: float,
    market_rate: float,
    remaining_days: int,
) -> float:
    """卖出时确认的价差收益。"""

    if remaining_days < 0:
        raise ValueError("剩余天数不得为负")
    return face_value * (buy_rate - market_rate) * remaining_days / 360.0


def unrealized_pnl(
    face_value: float,
    buy_rate: float,
    market_rate: float,
    remaining_days: int,
) -> float:
    return non_interest_income(
        face_value,
        buy_rate,
        market_rate,
        remaining_days,
    )


def funding_income(positive_cash: float, dr001: float, days: int = 1) -> float:
    if positive_cash < 0:
        raise ValueError("系统不存在负现金")
    return positive_cash * dr001 * days / 360.0


def funding_cost(
    bill_holding: float,
    positive_cash: float,
    dr001: float,
    days: int = 1,
) -> float:
    """Q005口径：票据和正现金都由负债支持。"""

    if bill_holding < 0 or positive_cash < 0:
        raise ValueError("持仓与现金不得为负")
    return (bill_holding + positive_cash) * dr001 * days / 360.0


def score_for_sale(
    *,
    buy_rate: float,
    market_rate: float,
    remaining_days: int,
    rwa_weight: float,
    spread_weight: float = 1.0,
    tenor_weight: float = 1.0,
    rwa_weight_penalty: float = 1.0,
) -> float:
    if buy_rate <= 0:
        spread_ratio = buy_rate - market_rate
    else:
        spread_ratio = (buy_rate - market_rate) / buy_rate
    return (
        spread_weight * spread_ratio
        + tenor_weight * remaining_days / 180.0
        - rwa_weight_penalty * rwa_weight
    )
