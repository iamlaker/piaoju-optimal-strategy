"""Full-fidelity standard answer run through SciPy/HiGHS in-memory API."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bill_agent.application import BillAgentService
from bill_agent.china_holidays import DEFAULT_CHINA_CALENDAR
from bill_agent.config import build_constraint_schedule, load_runtime_config
from bill_agent.db import BillDatabase
from bill_agent.lp import LPBuilder, LPSolver


def log(message: str) -> None:
    print(f"[full_highs] {message}", flush=True)


def main() -> None:
    database = BillDatabase(
        Path(
            os.environ.get(
                "BILL_DB_PATH",
                str(ROOT / "data" / "strategy_1231_base.sqlite"),
            )
        )
    )
    start = date.fromisoformat(os.environ.get("BILL_START", "2024-12-31"))
    horizon = int(os.environ.get("BILL_HORIZON_DAYS", "181"))
    accounting_start = start + timedelta(days=1)
    end = accounting_start + timedelta(days=horizon - 1)
    method = os.environ.get("HIGHS_METHOD", "highs-ipm")

    begin = time.perf_counter()
    log(f"start={start} end={end} db={database.path} method={method}")
    config = load_runtime_config(database)
    constraints = build_constraint_schedule(
        config,
        accounting_start,
        horizon,
        evaluation_end=end,
    )
    log(
        "month_end_balance="
        + json.dumps(
            {
                day.isoformat(): value
                for day, value in constraints.month_end_balance.items()
            },
            ensure_ascii=False,
        )
    )
    problem = BillAgentService(
        database,
        DEFAULT_CHINA_CALENDAR,
        objective_mode=config.objective_mode,
    ).build_problem_from_baseline(start, horizon, constraints)
    after_problem = time.perf_counter()
    log(
        f"problem built in {after_problem - begin:.2f}s "
        f"groups={len(problem.groups)} buy_families={len(problem.buy_families)}"
    )
    model = LPBuilder().build(problem)
    after_model = time.perf_counter()
    equality_count = model.a_eq.shape[0]
    inequality_count = model.a_ub.shape[0]
    nonzero_count = model.a_eq.nnz + model.a_ub.nnz
    log(
        f"model built in {after_model - after_problem:.2f}s "
        f"vars={model.index.size} eq={equality_count} ub={inequality_count} "
        f"nnz={nonzero_count}"
    )

    solution = LPSolver(method=method).solve(model)
    after_solve = time.perf_counter()
    log(
        f"solve finished success={solution.success} status={solution.status} "
        f"seconds={after_solve - after_model:.2f}"
    )
    total_buy = sum(solution.buys.values())
    total_sell = sum(solution.sells.values())
    terminal_cash = solution.cash.get(end, 0.0)

    standard_db_path = os.environ.get("BILL_STANDARD_ANSWER_DB")
    if standard_db_path and solution.success:
        standard_db = BillDatabase(Path(standard_db_path))
        standard_db.initialize()
        standard_db.record_solver_plan(
            decision_date=start,
            buys=dict(solution.buys),
            sells=dict(solution.sells),
            holdings={},
            cash=dict(solution.cash),
            constraint_margins=dict(solution.constraint_margins),
            shadow_prices=dict(solution.shadow_prices),
        )
        standard_db.record_standard_answer(
            decision_date=start,
            evaluation_end=end,
            solver=f"HiGHS in-memory / {method}",
            solver_status="OPTIMAL",
            objective=float(solution.objective or 0.0),
            objective_mode=problem.objective_mode.value,
            total_buy=total_buy,
            total_sell=total_sell,
            terminal_cash=terminal_cash,
            group_count=len(problem.groups),
            buy_family_count=len(problem.buy_families),
            variable_count=model.index.size,
            equality_count=equality_count,
            inequality_count=inequality_count,
            nonzero_count=nonzero_count,
            solve_seconds=after_solve - after_model,
            total_seconds=after_solve - begin,
        )

    print(
        json.dumps(
            {
                "success": solution.success,
                "status": solution.status,
                "message": solution.message,
                "objective": solution.objective,
                "total_buy": total_buy,
                "total_sell": total_sell,
                "terminal_cash": terminal_cash,
                "standard_answer_db": standard_db_path,
                "groups": len(problem.groups),
                "buy_families": len(problem.buy_families),
                "variables": model.index.size,
                "equalities": equality_count,
                "inequalities": inequality_count,
                "nonzeros": nonzero_count,
                "problem_seconds": after_problem - begin,
                "model_seconds": after_model - after_problem,
                "solve_seconds": after_solve - after_model,
                "total_seconds": after_solve - begin,
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
