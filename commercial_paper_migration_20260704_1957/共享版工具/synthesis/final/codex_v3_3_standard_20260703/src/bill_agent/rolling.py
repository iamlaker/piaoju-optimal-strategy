"""逐日滚动时域编排：每次求180天，只执行首日。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Callable, Sequence

from .lp import LPBuilder, LPInput, LPSolution, LPSolver


@dataclass(frozen=True, slots=True)
class RollingDayResult:
    decision_date: date
    success: bool
    solver_message: str
    executed_buy: float
    executed_sell: float
    objective: float | None


class RollingHorizonEngine:
    def __init__(
        self,
        problem_factory: Callable[[date, int], LPInput],
        execute_first_day: Callable[[date, LPSolution], tuple[float, float]],
        *,
        horizon_days: int = 180,
        evaluation_end: date | None = None,
        builder: LPBuilder | None = None,
        solver: LPSolver | None = None,
    ):
        if horizon_days <= 0:
            raise ValueError("滚动窗口必须大于0")
        self.problem_factory = problem_factory
        self.execute_first_day = execute_first_day
        self.horizon_days = horizon_days
        self.evaluation_end = evaluation_end
        self.builder = builder or LPBuilder()
        self.solver = solver or LPSolver()

    def run(self, decision_dates: Sequence[date]) -> list[RollingDayResult]:
        results: list[RollingDayResult] = []
        for decision_date in decision_dates:
            horizon = (
                (self.evaluation_end - decision_date).days + 1
                if self.evaluation_end is not None
                else self.horizon_days
            )
            if horizon <= 0:
                raise ValueError("决策日不得晚于评价截止日")
            problem = self.problem_factory(
                decision_date,
                horizon,
            )
            solution = self.solver.solve(self.builder.build(problem))
            if not solution.success:
                results.append(
                    RollingDayResult(
                        decision_date,
                        False,
                        solution.message,
                        0.0,
                        0.0,
                        None,
                    )
                )
                continue
            buy, sell = self.execute_first_day(decision_date, solution)
            results.append(
                RollingDayResult(
                    decision_date,
                    True,
                    solution.message,
                    buy,
                    sell,
                    solution.objective,
                )
            )
        return results
