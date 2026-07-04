"""SQLite到可配置截止日LP、首日逐票执行和账本回写。"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Mapping

from .aggregator import RATE_BUCKET_WIDTH, GroupKey, rate_bucket_low
from .calendar import (
    BusinessCalendar,
    market_tenor,
    month_end_crossings,
)
from .cohorts import build_uniform_buy_cohorts
from .db import (
    BillDatabase,
    PurchaseOrder,
    SaleOrder,
    cents_to_money,
    money_to_cents,
)
from .domain import (
    Bill,
    BillType,
    Source,
    default_bill_weight,
    market_rate_for_bill_type,
    non_interest_income,
    ObjectiveMode,
    off_balance_rwa_ratio,
    on_balance_rwa_ratio,
)
from .lp import (
    ConstraintSchedule,
    LPBuyFamily,
    LPGroup,
    LPInput,
    LPSolution,
    LPSolver,
    LPBuilder,
)
from .rates import RateRepository
from .scorer import ScoreWeights, select_for_sale


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    decision_date: date
    buy_amount: float
    sell_amount: float
    buy_trade_count: int
    sell_trade_count: int


class ExecutionConstraintError(RuntimeError):
    def __init__(self, violations: Mapping[str, float]):
        self.violations = dict(violations)
        detail = ", ".join(
            f"{key}={value:.2f}" for key, value in self.violations.items()
        )
        super().__init__(f"EXECUTION_CONSTRAINT_VIOLATION: {detail}")


def _stable_group_id(
    source: Source,
    bill_type: BillType,
    bucket: float,
    maturity_date: str,
    is_key_sector: bool,
    bill_weight: float,
) -> str:
    return "|".join(
        (
            source.value,
            bill_type.value,
            f"{bucket:.6f}",
            maturity_date,
            str(int(is_key_sector)),
            f"{bill_weight:.6f}",
        )
    )


def _row_bill_weight(row: Mapping[str, object]) -> float:
    value = row["bill_weight"] if "bill_weight" in row.keys() else None
    if value is not None:
        return float(value)
    return default_bill_weight(
        Source(str(row["source"])),
        BillType(str(row["bill_type"])),
    )


class BillAgentService:
    def __init__(
        self,
        database: BillDatabase,
        business_calendar: BusinessCalendar,
        *,
        rate_repository: RateRepository | None = None,
        bucket_width: float = RATE_BUCKET_WIDTH,
        score_weights: ScoreWeights = ScoreWeights(),
        objective_mode: ObjectiveMode = ObjectiveMode.COMPREHENSIVE_RETURN,
    ):
        self.database = database
        self.calendar = business_calendar
        self.rates = rate_repository or RateRepository(database)
        self.bucket_width = bucket_width
        self.score_weights = score_weights
        self.objective_mode = objective_mode
        self._sell_keys: dict[str, GroupKey] = {}
        self._groups: dict[str, LPGroup] = {}
        self._buy_families: dict[str, LPBuyFamily] = {}

    def build_problem(
        self,
        decision_date: date,
        horizon_days: int,
        constraints: ConstraintSchedule,
        *,
        initial_cash: float = 0.0,
    ) -> LPInput:
        self.database.initialize()
        end = decision_date + timedelta(days=horizon_days - 1)
        dates = [
            decision_date + timedelta(days=offset)
            for offset in range(horizon_days)
        ]
        curve = self.rates.daily_transfer_curve(decision_date, end)
        dr001 = self.rates.daily_dr001(decision_date, end)
        rows = self._load_relevant_bills(decision_date, end)
        groups, passive = self._portfolio_groups(
            rows,
            decision_date,
        )
        families = self._planning_buy_families(
            dates,
            curve,
            groups,
        )
        self._groups = groups
        self._buy_families = {
            family.family_id: family for family in families
        }
        trade_dates = frozenset(
            day for day in dates if self.calendar.is_workday(day)
        )
        return LPInput(
            dates=dates,
            groups=list(groups.values()),
            dr001=dr001,
            market_rates=curve,
            constraints=constraints,
            buy_families=families,
            passive_inflows=passive,
            initial_cash=initial_cash,
            trade_dates=trade_dates,
            objective_mode=self.objective_mode,
            initial_off_balance_rwa=self._initial_off_balance_rwa(
                decision_date,
                dates,
            ),
        )

    def build_problem_from_baseline(
        self,
        baseline_date: date,
        horizon_days: int,
        constraints: ConstraintSchedule,
        *,
        initial_cash: float = 0.0,
    ) -> LPInput:
        """Use a stock snapshot date, while accounting starts the next natural day."""

        self.database.initialize()
        accounting_start = baseline_date + timedelta(days=1)
        end = accounting_start + timedelta(days=horizon_days - 1)
        dates = [
            accounting_start + timedelta(days=offset)
            for offset in range(horizon_days)
        ]
        curve = self.rates.daily_transfer_curve(accounting_start, end)
        dr001 = self.rates.daily_dr001(accounting_start, end)
        rows = self._load_relevant_bills(
            accounting_start,
            end,
            include_maturing_on_start=True,
        )
        groups, passive = self._portfolio_groups(rows, baseline_date)
        families = self._planning_buy_families(dates, curve, groups)
        self._groups = groups
        self._buy_families = {
            family.family_id: family for family in families
        }
        first_trade_date = self.calendar.next_workday(baseline_date)
        trade_dates = frozenset(
            day
            for day in dates
            if day >= first_trade_date and self.calendar.is_workday(day)
        )
        return LPInput(
            dates=dates,
            groups=list(groups.values()),
            dr001=dr001,
            market_rates=curve,
            constraints=constraints,
            buy_families=families,
            passive_inflows=passive,
            initial_cash=initial_cash,
            trade_dates=trade_dates,
            objective_mode=self.objective_mode,
            initial_off_balance_rwa=self._initial_off_balance_rwa(
                accounting_start,
                dates,
            ),
        )

    def solve_and_execute(
        self,
        decision_date: date,
        horizon_days: int,
        constraints: ConstraintSchedule,
        *,
        initial_cash: float = 0.0,
    ) -> tuple[LPSolution, ExecutionResult | None]:
        problem = self.build_problem(
            decision_date,
            horizon_days,
            constraints,
            initial_cash=initial_cash,
        )
        solution = LPSolver().solve(LPBuilder().build(problem))
        if not solution.success:
            return solution, None
        self.database.record_solver_plan(
            decision_date=decision_date,
            buys=dict(solution.buys),
            sells=dict(solution.sells),
            holdings=dict(solution.holdings),
            cash=dict(solution.cash),
            constraint_margins=dict(solution.constraint_margins),
            shadow_prices=dict(solution.shadow_prices),
        )
        try:
            execution = self.execute_first_day(
                decision_date,
                solution,
                constraints=constraints,
                initial_cash=initial_cash,
            )
        except ExecutionConstraintError as error:
            return (
                LPSolution(
                    success=False,
                    status=4,
                    message=str(error),
                    objective=None,
                    buys=solution.buys,
                    sells=solution.sells,
                    holdings=solution.holdings,
                    cash=solution.cash,
                    relaxations=error.violations,
                ),
                None,
            )
        return solution, execution

    def execute_first_day(
        self,
        decision_date: date,
        solution: LPSolution,
        *,
        constraints: ConstraintSchedule | None = None,
        initial_cash: float = 0.0,
    ) -> ExecutionResult:
        if not self.calendar.is_workday(decision_date):
            return ExecutionResult(decision_date, 0, 0, 0, 0)
        connection = self.database.connect()
        try:
            holding_rows = connection.execute(
                """
                SELECT * FROM bills
                WHERE status='holding'
                  AND buy_date <= ?
                  AND adjusted_maturity_date > ?
                """,
                (decision_date.isoformat(), decision_date.isoformat()),
            ).fetchall()
        finally:
            connection.close()
        candidate_rows: list[Mapping[str, object]] = [
            dict(row) for row in holding_rows
        ]
        buy_amount = sell_amount = 0.0
        buy_count = sell_count = 0
        sale_orders: list[SaleOrder] = []
        purchase_orders: list[PurchaseOrder] = []
        execution_curve = self.rates.daily_transfer_curve(
            decision_date,
            decision_date,
        )

        # 先构造当日主动买入票据，使同日卖出能进入组内落票。
        for (day, family_id), target in solution.buys.items():
            if day != decision_date or target <= 0.01:
                continue
            family = self._buy_families[family_id]
            cohorts = build_uniform_buy_cohorts(
                buy_date=decision_date,
                crossings=family.tenor_crossings,
                market_rate=family.market_rate,
                business_calendar=self.calendar,
            )
            allocations = _allocate_cents(
                money_to_cents(target),
                [cohort.buy_fraction for cohort in cohorts],
            )
            for sequence, (cohort, amount_cents) in enumerate(
                zip(cohorts, allocations)
            ):
                if amount_cents <= 0:
                    continue
                _, cohort_market_rate, _ = self._active_cohort_terms(
                    decision_date,
                    cohort.maturity_date,
                    execution_curve,
                )
                cohort_amount = cents_to_money(amount_cents)
                payload = (
                    f"{decision_date}|{family.tenor_crossings}|{sequence}|"
                    f"{cohort.contractual_maturity_date}|{cohort_amount:.2f}"
                )
                bill_id = "A" + hashlib.sha256(
                    payload.encode("utf-8")
                ).hexdigest()[:24].upper()
                bill = Bill(
                    bill_id=bill_id,
                    project_code=12601,
                    source=Source.TRANSFER,
                    bill_type=BillType.SILVER,
                    face_value=cohort_amount,
                    remaining_face_value=cohort_amount,
                    buy_rate=cohort_market_rate,
                    buy_date=decision_date,
                    issue_date=None,
                    contractual_maturity_date=cohort.contractual_maturity_date,
                    adjusted_maturity_date=cohort.maturity_date,
                    bill_weight=default_bill_weight(
                        Source.TRANSFER,
                        BillType.SILVER,
                    ),
                )
                purchase_orders.append(
                    PurchaseOrder(bill, cohort_market_rate, family_id)
                )
                candidate_rows.append(
                    {
                        "id": bill_id,
                        "status": "holding",
                        "source": Source.TRANSFER.value,
                        "bill_type": BillType.SILVER.value,
                        "adjusted_maturity_date":
                            cohort.maturity_date.isoformat(),
                        "buy_rate": cohort_market_rate,
                        "is_key_sector": 0,
                        "bill_weight": default_bill_weight(
                            Source.TRANSFER,
                            BillType.SILVER,
                        ),
                        "remaining_face_value_cents": amount_cents,
                    }
                )
                buy_amount += cohort_amount
                buy_count += 1

        candidates_by_key: dict[GroupKey, list[Mapping[str, object]]] = (
            defaultdict(list)
        )
        for row in candidate_rows:
            maturity = date.fromisoformat(
                str(row["adjusted_maturity_date"])
            )
            source = Source(str(row["source"]))
            bill_type = BillType(str(row["bill_type"]))
            candidates_by_key[
                GroupKey(
                    source=source,
                    bill_type=bill_type,
                    month_end_crossings=month_end_crossings(
                        decision_date,
                        maturity,
                    ),
                    rate_bucket_low=rate_bucket_low(
                        float(row["buy_rate"]),
                        self.bucket_width,
                    ),
                    maturity_year_month=maturity.strftime("%Y-%m"),
                    is_key_sector=bool(row["is_key_sector"]),
                    bill_weight=_row_bill_weight(row),
                    adjusted_maturity_date=maturity.isoformat(),
                )
            ].append(row)

        # 每个库存组仅消费LP首日卖出指令。
        for (day, group_id), target in solution.sells.items():
            if day != decision_date or target <= 0.01:
                continue
            key = self._sell_keys.get(group_id)
            if key is None:
                continue
            tenor = market_tenor(
                decision_date,
                self._groups[group_id].maturity_date,
            )
            market_rate = market_rate_for_bill_type(
                self.rates.daily_transfer_curve(
                    decision_date,
                    decision_date,
                )[(decision_date, tenor)],
                self._groups[group_id].bill_type,
            )
            selected = select_for_sale(
                candidates_by_key.get(key, ()),
                group_key=key,
                target_amount=target,
                decision_date=decision_date,
                market_rate=market_rate,
                weights=self.score_weights,
                bucket_width=self.bucket_width,
            )
            for item in selected:
                pnl = non_interest_income(
                    item.amount,
                    item.buy_rate,
                    market_rate,
                    item.remaining_days,
                )
                sale_orders.append(
                    SaleOrder(
                        bill_id=item.bill_id,
                        decision_date=decision_date,
                        amount=item.amount,
                        market_rate=market_rate,
                        realized_pnl=pnl,
                        score=item.score,
                        group_key=group_id,
                    )
                )
                sell_amount += item.amount
                sell_count += 1
        if constraints is not None:
            self._check_first_day_constraints(
                decision_date,
                constraints,
                candidate_rows,
                sale_orders,
                buy_amount,
                sell_amount,
                initial_cash,
            )
        self.database.execute_batch(
            purchases=purchase_orders,
            sales=sale_orders,
        )
        return ExecutionResult(
            decision_date,
            round(buy_amount, 2),
            round(sell_amount, 2),
            buy_count,
            sell_count,
        )

    def _check_first_day_constraints(
        self,
        decision_date: date,
        constraints: ConstraintSchedule,
        candidate_rows: list[Mapping[str, object]],
        sale_orders: list[SaleOrder],
        buy_amount: float,
        sell_amount: float,
        initial_cash: float,
    ) -> None:
        # ponytail: one-day pre-commit gate; full replay remains validator.py.
        remaining = {
            str(row["id"]): int(row["remaining_face_value_cents"])
            for row in candidate_rows
        }
        by_id = {str(row["id"]): row for row in candidate_rows}
        sold_cents_by_bill: dict[str, int] = defaultdict(int)
        for order in sale_orders:
            cents = money_to_cents(order.amount)
            remaining[order.bill_id] = remaining.get(order.bill_id, 0) - cents
            sold_cents_by_bill[order.bill_id] += cents

        holding = key_holding = on_rwa = 0.0
        for bill_id, cents in remaining.items():
            if cents <= 0:
                continue
            row = by_id[bill_id]
            amount = cents_to_money(cents)
            holding += amount
            if bool(row["is_key_sector"]):
                key_holding += amount
            on_rwa += amount * on_balance_rwa_ratio(_row_bill_weight(row))

        off_rwa = self._initial_off_balance_rwa(
            decision_date,
            [decision_date],
        ).get(decision_date, 0.0)
        for bill_id, cents in sold_cents_by_bill.items():
            row = by_id[bill_id]
            source = Source(str(row["source"]))
            bill_type = BillType(str(row["bill_type"]))
            off_rwa += cents_to_money(cents) * off_balance_rwa_ratio(
                source,
                bill_type,
                _row_bill_weight(row),
            )

        cash = max(0.0, initial_cash + sell_amount - buy_amount)
        scale = holding + cash
        tol = 0.01
        violations: dict[str, float] = {}

        limit = constraints.total_scale.get(decision_date)
        if limit is not None and scale > limit + tol:
            violations[f"C1@{decision_date}"] = scale - limit
        target = constraints.month_end_balance.get(decision_date)
        if target is not None and abs(holding - target) > tol:
            violations[f"C2@{decision_date}"] = abs(holding - target)
        limit = constraints.on_balance_rwa_limit.get(decision_date)
        if limit is not None and on_rwa > limit + tol:
            violations[f"C3@{decision_date}"] = on_rwa - limit
        limit = constraints.off_balance_rwa_limit.get(decision_date)
        if limit is not None and off_rwa > limit + tol:
            violations[f"C4@{decision_date}"] = off_rwa - limit
        limit = constraints.daily_buy_limit.get(decision_date)
        if limit is not None and buy_amount > limit + tol:
            violations[f"C5@{decision_date}"] = buy_amount - limit
        limit = constraints.daily_sell_limit.get(decision_date)
        if limit is not None and sell_amount > limit + tol:
            violations[f"C6@{decision_date}"] = sell_amount - limit
        minimum = constraints.key_sector_minimum.get(decision_date)
        if minimum is not None and key_holding + tol < minimum:
            violations[f"C7@{decision_date}"] = minimum - key_holding
        if violations:
            raise ExecutionConstraintError(violations)

    def _load_relevant_bills(
        self,
        start: date,
        end: date,
        *,
        include_maturing_on_start: bool = False,
    ):
        connection = self.database.connect()
        try:
            maturity_operator = ">=" if include_maturing_on_start else ">"
            return connection.execute(
                f"""
                SELECT * FROM bills
                WHERE status='holding'
                  AND buy_date <= ?
                  AND adjusted_maturity_date {maturity_operator} ?
                """,
                (end.isoformat(), start.isoformat()),
            ).fetchall()
        finally:
            connection.close()

    def _portfolio_groups(
        self,
        rows,
        decision_date: date,
    ) -> tuple[dict[str, LPGroup], dict[tuple[date, str], float]]:
        buckets: dict[tuple, dict] = {}
        for row in rows:
            source = Source(row["source"])
            bill_type = BillType(row["bill_type"])
            maturity = date.fromisoformat(row["adjusted_maturity_date"])
            buy_date = date.fromisoformat(row["buy_date"])
            buy_rate = float(row["buy_rate"])
            bucket = rate_bucket_low(buy_rate, self.bucket_width)
            is_key = bool(row["is_key_sector"])
            bill_weight = _row_bill_weight(row)
            stable = (
                source,
                bill_type,
                bucket,
                maturity.isoformat(),
                is_key,
                bill_weight,
            )
            item = buckets.setdefault(
                stable,
                {
                    "initial": 0.0,
                    "passive": defaultdict(float),
                },
            )
            amount = int(row["remaining_face_value_cents"]) / 100.0
            if buy_date <= decision_date:
                item["initial"] += amount
            else:
                item["passive"][buy_date] += amount

        groups: dict[str, LPGroup] = {}
        passive: dict[tuple[date, str], float] = {}
        self._sell_keys = {}
        for stable, item in buckets.items():
            source, bill_type, bucket, maturity_iso, is_key, bill_weight = stable
            group_id = _stable_group_id(*stable)
            maturity = date.fromisoformat(maturity_iso)
            group = LPGroup(
                group_id=group_id,
                source=source,
                bill_type=bill_type,
                maturity_date=maturity,
                buy_rate=bucket,
                is_key_sector=is_key,
                initial_holding=item["initial"],
                on_balance_rwa_weight=on_balance_rwa_ratio(bill_weight),
                off_balance_rwa_weight=off_balance_rwa_ratio(
                    source,
                    bill_type,
                    bill_weight,
                ),
                # C9只限制12602主动买入；存量及被动流入均可主动卖出。
                sell_allowed=True,
            )
            groups[group_id] = group
            for buy_date, amount in item["passive"].items():
                passive[(buy_date, group_id)] = amount
            crossings = month_end_crossings(
                decision_date,
                maturity,
            )
            self._sell_keys[group_id] = GroupKey(
                source=source,
                bill_type=bill_type,
                month_end_crossings=crossings,
                rate_bucket_low=bucket,
                maturity_year_month=maturity.strftime("%Y-%m"),
                is_key_sector=is_key,
                bill_weight=bill_weight,
                adjusted_maturity_date=maturity_iso,
            )
        return groups, passive

    def _planning_buy_families(
        self,
        dates: list[date],
        curve: Mapping[tuple[date, str], float],
        groups: dict[str, LPGroup],
    ) -> list[LPBuyFamily]:
        families: list[LPBuyFamily] = []
        for buy_date in dates:
            if not self.calendar.is_workday(buy_date):
                continue
            for crossings in range(1, 7):
                tenor = f"{crossings}M"
                market_rate = curve[(buy_date, tenor)]
                family_id = (
                    f"ACTIVE|{buy_date.isoformat()}|{tenor}"
                )
                allocations: dict[str, float] = defaultdict(float)
                for cohort in build_uniform_buy_cohorts(
                    buy_date=buy_date,
                    crossings=crossings,
                    market_rate=market_rate,
                    business_calendar=self.calendar,
                ):
                    maturity_iso = cohort.maturity_date.isoformat()
                    group_id, _, bucket = self._active_cohort_terms(
                        buy_date,
                        cohort.maturity_date,
                        curve,
                    )
                    allocations[group_id] += cohort.buy_fraction
                    if group_id not in groups:
                        groups[group_id] = LPGroup(
                            group_id=group_id,
                            source=Source.TRANSFER,
                            bill_type=BillType.SILVER,
                            maturity_date=cohort.maturity_date,
                            buy_rate=bucket,
                            on_balance_rwa_weight=on_balance_rwa_ratio(
                                default_bill_weight(
                                    Source.TRANSFER,
                                    BillType.SILVER,
                                )
                            ),
                            off_balance_rwa_weight=off_balance_rwa_ratio(
                                Source.TRANSFER,
                                BillType.SILVER,
                                default_bill_weight(
                                    Source.TRANSFER,
                                    BillType.SILVER,
                                ),
                            ),
                        )
                        self._sell_keys[group_id] = GroupKey(
                            source=Source.TRANSFER,
                            bill_type=BillType.SILVER,
                            month_end_crossings=month_end_crossings(
                                buy_date,
                                cohort.maturity_date,
                            ),
                            rate_bucket_low=bucket,
                            maturity_year_month=cohort.maturity_date.strftime("%Y-%m"),
                            is_key_sector=False,
                            bill_weight=default_bill_weight(
                                Source.TRANSFER,
                                BillType.SILVER,
                            ),
                            adjusted_maturity_date=maturity_iso,
                        )
                families.append(
                    LPBuyFamily(
                        family_id=family_id,
                        buy_date=buy_date,
                        tenor_crossings=crossings,
                        market_rate=market_rate,
                        allocations=dict(allocations),
                    )
                )
        return families

    def _active_cohort_terms(
        self,
        buy_date: date,
        adjusted_maturity_date: date,
        curve: Mapping[tuple[date, str], float],
    ) -> tuple[str, float, float]:
        """按实际兑付日确定主动买入 cohort 的市场 tenor 与利率。"""

        tenor = market_tenor(buy_date, adjusted_maturity_date)
        market_rate = float(curve[(buy_date, tenor)])
        bucket = rate_bucket_low(market_rate, self.bucket_width)
        group_id = _stable_group_id(
            Source.TRANSFER,
            BillType.SILVER,
            bucket,
            adjusted_maturity_date.isoformat(),
            False,
            default_bill_weight(Source.TRANSFER, BillType.SILVER),
        )
        return group_id, market_rate, bucket

    def _initial_off_balance_rwa(
        self,
        decision_date: date,
        dates: list[date],
    ) -> dict[date, float]:
        """历史卖断且在检查日尚未到期的表外RWA。"""

        connection = self.database.connect()
        try:
            rows = connection.execute(
                """
                SELECT b.adjusted_maturity_date, b.source, b.bill_type,
                       b.bill_weight,
                       SUM(t.amount_cents) AS amount_cents
                FROM trades t
                JOIN bills b ON b.id=t.bill_id
                WHERE t.trade_type='sell'
                  AND t.decision_date < ?
                  AND b.adjusted_maturity_date > ?
                GROUP BY b.adjusted_maturity_date, b.source, b.bill_type,
                         b.bill_weight
                """,
                (decision_date.isoformat(), decision_date.isoformat()),
            ).fetchall()
        finally:
            connection.close()
        cohorts = [
            (
                date.fromisoformat(row["adjusted_maturity_date"]),
                int(row["amount_cents"]) / 100.0,
                off_balance_rwa_ratio(
                    Source(row["source"]),
                    BillType(row["bill_type"]),
                    float(row["bill_weight"]),
                ),
            )
            for row in rows
        ]
        return {
            current: sum(
                amount * weight
                for maturity, amount, weight in cohorts
                if current < maturity
            )
            for current in dates
        }


def _allocate_cents(total_cents: int, fractions: list[float]) -> list[int]:
    """按比例分配整数分，最大余数法保证分项之和精确等于总额。"""

    if total_cents < 0:
        raise ValueError("分配总额不得为负")
    if not fractions or any(fraction < 0 for fraction in fractions):
        raise ValueError("分配比例必须为非负且非空")
    fraction_total = sum(fractions)
    if fraction_total <= 0:
        raise ValueError("分配比例之和必须大于0")
    raw = [
        total_cents * fraction / fraction_total
        for fraction in fractions
    ]
    allocated = [int(value) for value in raw]
    remainder = total_cents - sum(allocated)
    order = sorted(
        range(len(raw)),
        key=lambda index: (-(raw[index] - allocated[index]), index),
    )
    for index in order[:remainder]:
        allocated[index] += 1
    return allocated
