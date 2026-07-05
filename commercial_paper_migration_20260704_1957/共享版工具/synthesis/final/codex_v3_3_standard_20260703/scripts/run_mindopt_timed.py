"""Run the full-fidelity LP with MindOpt and skip fallback diagnostics.

This is a timing-oriented entrypoint. It uses the same LPBuilder and MindOpt
MPS path as ``smoke_mindopt_model.py``. The only intentional difference is
that a non-optimal MindOpt result is reported immediately instead of launching
the minimum-relaxation diagnostic model.
"""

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
    print(f"[mindopt_timed] {message}", flush=True)


def main() -> int:
    database = BillDatabase(
        Path(os.environ.get("BILL_DB_PATH", str(ROOT / "data" / "strategy_1231_base.sqlite")))
    )
    start = date.fromisoformat(os.environ.get("BILL_START", "2024-12-31"))
    horizon = int(os.environ.get("BILL_HORIZON_DAYS", "31"))
    accounting_start = start + timedelta(days=1)
    end = accounting_start + timedelta(days=horizon - 1)
    begin = time.perf_counter()
    log(f"start={start} end={end} db={database.path}")

    config = load_runtime_config(database)
    constraints = build_constraint_schedule(
        config,
        accounting_start,
        horizon,
        evaluation_end=end,
    )
    if os.environ.get("BILL_DISABLE_C2") == "1":
        constraints = type(constraints)(
            total_scale=constraints.total_scale,
            month_end_balance={},
            on_balance_rwa_limit=constraints.on_balance_rwa_limit,
            off_balance_rwa_limit=constraints.off_balance_rwa_limit,
            total_rwa_limit=constraints.total_rwa_limit,
            daily_buy_limit=constraints.daily_buy_limit,
            daily_sell_limit=constraints.daily_sell_limit,
            key_sector_minimum=constraints.key_sector_minimum,
            monthly_non_interest_minimum=constraints.monthly_non_interest_minimum,
        )
    log(
        "month_end_balance="
        + json.dumps(
            {day.isoformat(): value for day, value in constraints.month_end_balance.items()},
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
    eq_count = model.a_eq.shape[0]
    ub_count = model.a_ub.shape[0]
    nnz = model.a_eq.nnz + model.a_ub.nnz
    log(
        f"model built in {after_model - after_problem:.2f}s "
        f"vars={model.index.size} eq={eq_count} ub={ub_count} nnz={nnz}"
    )

    solver = LPSolver(
        method="mindopt",
        options={
            "mindopt_timeout": float(os.environ.get("MINDOPT_MAX_TIME", "1200")),
            "mindopt_threads": int(os.environ.get("MINDOPT_THREADS", "16")),
            "mindopt_method": int(os.environ.get("MINDOPT_METHOD", "2")),
        },
    )
    result = solver._solve_mindopt(model)
    after_solve = time.perf_counter()
    log(
        f"mindopt returned success={bool(result.success)} status={int(result.status)} "
        f"seconds={after_solve - after_model:.2f}"
    )

    payload = {
        "success": bool(result.success),
        "status": int(result.status),
        "message": str(result.message),
        "groups": len(problem.groups),
        "buy_families": len(problem.buy_families),
        "variables": model.index.size,
        "equalities": eq_count,
        "inequalities": ub_count,
        "nonzeros": nnz,
        "problem_seconds": after_problem - begin,
        "model_seconds": after_model - after_problem,
        "mindopt_seconds": after_solve - after_model,
        "total_seconds_before_extract": after_solve - begin,
    }

    if not result.success:
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
        return 2

    solution = LPSolver._extract(
        model,
        result.x,
        -float(result.fun + model.objective_constant),
        result=result,
    )
    after_extract = time.perf_counter()
    total_buy = sum(solution.buys.values())
    total_sell = sum(solution.sells.values())
    terminal_cash = solution.cash.get(end, 0.0)
    standard_db_path = os.environ.get("BILL_STANDARD_ANSWER_DB")
    if standard_db_path:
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
            solver="MindOpt 2.3.0 / IPM / 16 threads",
            solver_status="OPTIMAL",
            objective=float(solution.objective or 0.0),
            objective_mode=problem.objective_mode.value,
            total_buy=total_buy,
            total_sell=total_sell,
            terminal_cash=terminal_cash,
            group_count=len(problem.groups),
            buy_family_count=len(problem.buy_families),
            variable_count=model.index.size,
            equality_count=eq_count,
            inequality_count=ub_count,
            nonzero_count=nnz,
            solve_seconds=after_solve - after_model,
            total_seconds=after_extract - begin,
        )

    payload.update(
        {
            "objective": solution.objective,
            "total_buy": total_buy,
            "total_sell": total_sell,
            "terminal_cash": terminal_cash,
            "extract_and_write_seconds": after_extract - after_solve,
            "total_seconds": after_extract - begin,
            "standard_answer_db": standard_db_path,
        }
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
