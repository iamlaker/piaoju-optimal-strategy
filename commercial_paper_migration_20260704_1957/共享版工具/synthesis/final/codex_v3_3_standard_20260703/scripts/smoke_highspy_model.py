"""Full-fidelity LP smoke using native highspy options."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from scipy.sparse import csc_array, vstack

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import highspy

from bill_agent.application import BillAgentService
from bill_agent.china_holidays import DEFAULT_CHINA_CALENDAR
from bill_agent.config import RuntimeConfig, build_constraint_schedule
from bill_agent.db import BillDatabase
from bill_agent.lp import LPBuilder


def main() -> None:
    database = BillDatabase(
        Path(
            os.environ.get(
                "BILL_DB_PATH",
                str(ROOT / "output" / "v3_3_1231" / "strategy_1231.sqlite"),
            )
        )
    )
    start = date.fromisoformat(os.environ.get("BILL_START", "2024-12-31"))
    horizon = int(os.environ.get("BILL_HORIZON_DAYS", "30"))
    accounting_start = start + timedelta(days=1)
    end = accounting_start + timedelta(days=horizon - 1)
    constraints = build_constraint_schedule(
        RuntimeConfig(start_date=start, evaluation_end=end),
        accounting_start,
        horizon,
        evaluation_end=end,
    )
    config = RuntimeConfig(start_date=start, evaluation_end=end)
    service = BillAgentService(
        database,
        DEFAULT_CHINA_CALENDAR,
        objective_mode=config.objective_mode,
    )
    begin = time.perf_counter()
    problem = service.build_problem_from_baseline(start, horizon, constraints)
    after_problem = time.perf_counter()
    model = LPBuilder().build(problem)
    after_model = time.perf_counter()
    print(
        json.dumps(
            {
                "stage": "built",
                "groups": len(problem.groups),
                "buy_families": len(problem.buy_families),
                "variables": model.index.size,
                "equalities": model.a_eq.shape[0],
                "inequalities": model.a_ub.shape[0],
                "nnz_eq": model.a_eq.nnz,
                "nnz_ub": model.a_ub.nnz,
                "problem_seconds": after_problem - begin,
                "model_seconds": after_model - after_problem,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    result = solve_highspy(model)
    after_solve = time.perf_counter()
    print(
        json.dumps(
            {
                **result,
                "solve_seconds": after_solve - after_model,
                "total_seconds": after_solve - begin,
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )


def solve_highspy(model) -> dict[str, object]:
    scale_inf = 1e30
    n_ub = model.a_ub.shape[0]
    matrix = csc_array(vstack((model.a_ub, model.a_eq)))
    lower = np.array([b[0] if b[0] is not None else -scale_inf for b in model.bounds])
    upper = np.array([b[1] if b[1] is not None else scale_inf for b in model.bounds])
    row_lower = np.concatenate((np.full(n_ub, -scale_inf), model.b_eq))
    row_upper = np.concatenate((model.b_ub, model.b_eq))

    lp = highspy.HighsLp()
    lp.num_col_ = model.index.size
    lp.num_row_ = matrix.shape[0]
    lp.col_cost_ = model.c
    lp.col_lower_ = lower
    lp.col_upper_ = upper
    lp.row_lower_ = row_lower
    lp.row_upper_ = row_upper
    lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
    lp.a_matrix_.num_col_ = model.index.size
    lp.a_matrix_.num_row_ = matrix.shape[0]
    lp.a_matrix_.start_ = matrix.indptr
    lp.a_matrix_.index_ = matrix.indices
    lp.a_matrix_.value_ = matrix.data

    highs = highspy.Highs()
    highs.setOptionValue("solver", os.environ.get("HIGHS_SOLVER", "ipm"))
    highs.setOptionValue("parallel", "on")
    highs.setOptionValue("threads", int(os.environ.get("HIGHS_THREADS", "0")))
    highs.setOptionValue("run_crossover", os.environ.get("HIGHS_CROSSOVER", "off"))
    highs.setOptionValue("presolve", "on")
    highs.setOptionValue("time_limit", float(os.environ.get("HIGHS_TIME_LIMIT", "3600")))
    highs.setOptionValue("output_flag", False)
    highs.passModel(lp)
    highs.run()
    info = highs.getInfo()
    status = highs.getModelStatus()
    return {
        "model_status": str(status),
        "message": highs.modelStatusToString(status),
        "objective": info.objective_function_value,
        "simplex_iterations": info.simplex_iteration_count,
        "ipm_iterations": info.ipm_iteration_count,
        "crossover_iterations": info.crossover_iteration_count,
    }


if __name__ == "__main__":
    main()
