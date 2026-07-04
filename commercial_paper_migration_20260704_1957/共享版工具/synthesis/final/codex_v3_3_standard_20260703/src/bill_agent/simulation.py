"""自然日滚动模拟：到期、被动流入、工作日求解、现金与状态落库。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from .application import BillAgentService, ExecutionResult
from .db import BillDatabase
from .lp import ConstraintSchedule
from .passive_forecast import ensure_direct_forecasts


@dataclass(frozen=True, slots=True)
class SimulationDay:
    day: date
    opening_cash: float
    maturity_cash: float
    passive_buy: float
    active_buy: float
    sell: float
    closing_cash: float
    solver_success: bool
    solver_message: str
    objective: float | None


class SimulationRunner:
    def __init__(
        self,
        database: BillDatabase,
        service: BillAgentService,
        constraint_provider: Callable[[date, int], ConstraintSchedule],
        *,
        horizon_days: int = 180,
        evaluation_end: date | None = None,
    ):
        if horizon_days <= 0:
            raise ValueError("滚动窗口必须大于0")
        self.database = database
        self.service = service
        self.constraint_provider = constraint_provider
        self.horizon_days = horizon_days
        self.evaluation_end = evaluation_end

    def run(
        self,
        start: date,
        end: date,
        *,
        initial_cash: float = 0.0,
    ) -> list[SimulationDay]:
        if end < start:
            raise ValueError("模拟结束日不得早于开始日")
        self.database.initialize()
        ensure_direct_forecasts(
            self.database,
            self.service.calendar,
            self.evaluation_end or end,
        )
        cash = initial_cash
        output: list[SimulationDay] = []
        current = start
        while current <= end:
            self._ensure_not_already_run(current)
            opening_cash = cash
            _, maturity_cash = self.database.mature_due(current)
            passive_buy = self._passive_buy_amount(current)
            cash = max(0.0, cash + maturity_cash - passive_buy)
            execution: ExecutionResult | None = None
            objective: float | None = None
            if self.service.calendar.is_workday(current):
                horizon = (
                    (self.evaluation_end - current).days + 1
                    if self.evaluation_end is not None
                    else self.horizon_days
                )
                if horizon <= 0:
                    raise ValueError("模拟日不得晚于评价截止日")
                solution, execution = self.service.solve_and_execute(
                    current,
                    horizon,
                    self.constraint_provider(current, horizon),
                    initial_cash=cash,
                )
                success = solution.success
                message = solution.message
                objective = solution.objective
                if not success:
                    self.database.record_solver_diagnostic(
                        decision_date=current,
                        relaxations=dict(solution.relaxations),
                        emergency_buys=dict(solution.emergency_buys),
                        emergency_sells=dict(solution.emergency_sells),
                    )
                    if solution.relaxations:
                        message += " | 最小松弛: " + ", ".join(
                            f"{key}={value:.2f}"
                            for key, value in solution.relaxations.items()
                        )
                if execution is not None:
                    cash = max(
                        0.0,
                        cash + execution.sell_amount - execution.buy_amount,
                    )
            else:
                success = True
                message = "NON_TRADE_DAY"
            active_buy = execution.buy_amount if execution else 0.0
            sell = execution.sell_amount if execution else 0.0
            day_result = SimulationDay(
                current,
                opening_cash,
                maturity_cash,
                passive_buy,
                active_buy,
                sell,
                cash,
                success,
                message,
                objective,
            )
            self.database.record_simulation_day(
                simulation_date=current,
                opening_cash=opening_cash,
                maturity_cash=maturity_cash,
                passive_buy=passive_buy,
                active_buy=active_buy,
                sell=sell,
                closing_cash=cash,
                solver_success=success,
                solver_message=message,
                objective=objective,
            )
            self.database.record_portfolio_snapshot(current)
            output.append(day_result)
            current += timedelta(days=1)
        return output

    def _passive_buy_amount(self, current: date) -> float:
        connection = self.database.connect()
        try:
            value = connection.execute(
                """
                SELECT COALESCE(SUM(face_value_cents),0)/100.0
                FROM bills
                WHERE buy_date=? AND project_code != 12601
                """,
                (current.isoformat(),),
            ).fetchone()[0]
        finally:
            connection.close()
        return float(value)

    def _ensure_not_already_run(self, current: date) -> None:
        connection = self.database.connect()
        try:
            exists = connection.execute(
                """
                SELECT 1 FROM simulation_daily
                WHERE simulation_date=?
                """,
                (current.isoformat(),),
            ).fetchone()
        finally:
            connection.close()
        if exists:
            raise RuntimeError(f"{current}已执行，禁止重复滚动")
