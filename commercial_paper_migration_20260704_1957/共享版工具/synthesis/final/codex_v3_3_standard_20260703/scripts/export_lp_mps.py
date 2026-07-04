"""Export the current full-fidelity LP to MPS for external solvers."""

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
    output = Path(
        os.environ.get(
            "BILL_MPS_PATH",
            str(ROOT.parent / "_benchmarks" / f"lp_{horizon}d.mps"),
        )
    )
    output.parent.mkdir(parents=True, exist_ok=True)

    begin = time.perf_counter()
    constraints = build_constraint_schedule(
        RuntimeConfig(start_date=start, evaluation_end=end),
        accounting_start,
        horizon,
        evaluation_end=end,
    )
    problem = BillAgentService(database, DEFAULT_CHINA_CALENDAR).build_problem_from_baseline(
        start, horizon, constraints
    )
    model = LPBuilder().build(problem)
    after_model = time.perf_counter()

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
    write_status = highs.writeModel(str(output))
    after_write = time.perf_counter()

    print(
        json.dumps(
            {
                "mps": str(output),
                "groups": len(problem.groups),
                "buy_families": len(problem.buy_families),
                "variables": model.index.size,
                "rows": matrix.shape[0],
                "nnz": matrix.nnz,
                "model_seconds": after_model - begin,
                "write_seconds": after_write - after_model,
                "total_seconds": after_write - begin,
                "write_status": str(write_status),
                "exists": output.exists(),
                "bytes": output.stat().st_size if output.exists() else 0,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
