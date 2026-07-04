"""Try OR-Tools MathOpt on an exported MPS model."""

from __future__ import annotations

import json
import os
import time
from datetime import timedelta
from pathlib import Path

from ortools.math_opt.io.python import mps_converter
from ortools.math_opt.python import mathopt, model


def main() -> None:
    path = Path(
        os.environ.get(
            "BILL_MPS_PATH",
            r"D:\share-workplace\commercial-paper\_benchmarks\lp_30d.mps",
        )
    )
    solver = getattr(
        mathopt.SolverType,
        os.environ.get("ORTOOLS_SOLVER", "PDLP").upper(),
    )
    limit = float(os.environ.get("ORTOOLS_TIME_LIMIT", "300"))

    begin = time.perf_counter()
    proto = mps_converter.mps_to_model_proto(path.read_text())
    after_parse = time.perf_counter()
    opt_model = model.Model.from_model_proto(proto)
    after_model = time.perf_counter()
    params = mathopt.SolveParameters(
        time_limit=timedelta(seconds=limit),
        threads=int(os.environ.get("ORTOOLS_THREADS", "0")) or None,
        enable_output=os.environ.get("ORTOOLS_LOG", "0") == "1",
    )
    result = mathopt.solve(opt_model, solver, params=params)
    after_solve = time.perf_counter()

    print(
        json.dumps(
            {
                "solver": solver.name,
                "termination": str(result.termination.reason),
                "objective": (
                    None
                    if not result.solutions
                    else result.solutions[0].primal_solution.objective_value
                ),
                "parse_seconds": after_parse - begin,
                "model_seconds": after_model - after_parse,
                "solve_seconds": after_solve - after_model,
                "total_seconds": after_solve - begin,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
