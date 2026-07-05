"""Detached MindOpt job runner for long full-fidelity LP solves.

The runner separates three phases:

1. ``start`` builds the exact LP, exports MPS, starts ``mindopt.exe`` as a
   detached process, and writes ``job.json``.
2. ``status`` reports process state, log tail, solution-file presence, and
   parsed MindOpt status if available.
3. ``finalize`` rebuilds the same deterministic LP, reads the MindOpt ``.sol``
   file, extracts operations, and writes the standard-answer SQLite tables.

This keeps long solver runs outside Streamlit/Codex request lifetimes while
preserving the exact model used by the existing in-process solver.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


DEFAULT_MINDOPT = r"D:\Program Files (x86)\mindopt\2.3.0\win64-x86\bin\mindopt.exe"
DEFAULT_EXTRA_PARAMS = ("SolutionTarget=1",)


def _param_name(param: str) -> str:
    return param.split("=", 1)[0].strip().lower()


def default_extra_params(user_params: Sequence[str]) -> list[str]:
    user_names = {_param_name(param) for param in user_params}
    defaults = [
        param
        for param in DEFAULT_EXTRA_PARAMS
        if _param_name(param) not in user_names
    ]
    return defaults + list(user_params)


def json_dump(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def json_load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_submission(job_dir: Path) -> dict[str, Any]:
    path = job_dir / "submission.json"
    return json_load(path) if path.exists() else {}


def process_alive(pid: int) -> bool:
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return str(pid) in completed.stdout


def terminate_process(pid: int) -> bool:
    if os.name == "nt":
        completed = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            text=True,
            capture_output=True,
            check=False,
        )
        return completed.returncode == 0
    try:
        os.kill(pid, 15)
    except OSError:
        return False
    return True


def parse_solution_status(sol_path: Path) -> str | None:
    if not sol_path.exists():
        return None
    with sol_path.open(encoding="utf-8") as file:
        for line in file:
            stripped = line.strip()
            if stripped.startswith("PROBLEM STATUS"):
                return stripped.split(":", 1)[1].strip()
    return None


def tail(path: Path, lines: int) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]


PROGRESS_RE = re.compile(
    r"^\s*(?P<iteration>\d+)\s+"
    r"(?P<objective>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<dual_inf>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<primal_inf>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<seconds>\d+(?:\.\d+)?)s"
)
IPM_PROGRESS_RE = re.compile(
    r"^\s*(?P<iteration>\d+)\s+"
    r"(?P<primal_objective>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<dual_objective>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<primal_feasibility>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<dual_feasibility>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<gap_feasibility>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<mu>[-+]?\d+(?:\.\d+)?e[-+]?\d+)\s+"
    r"(?P<seconds>\d+(?:\.\d+)?)s"
)


def parse_latest_progress(stdout_path: Path) -> dict[str, Any] | None:
    if not stdout_path.exists():
        return None
    phase: str | None = None
    latest: dict[str, Any] | None = None
    for line in stdout_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "Interior point method started" in line:
            phase = "IPM"
            continue
        if "Simplex method started" in line:
            phase = "Simplex"
            continue
        match = PROGRESS_RE.match(line)
        if match:
            latest = {
                "phase": phase,
                "iteration": int(match.group("iteration")),
                "objective": float(match.group("objective")),
                "dual_inf": float(match.group("dual_inf")),
                "primal_inf": float(match.group("primal_inf")),
                "solver_seconds": float(match.group("seconds")),
            }
            continue
        match = IPM_PROGRESS_RE.match(line)
        if match:
            latest = {
                "phase": "IPM",
                "iteration": int(match.group("iteration")),
                "primal_objective": float(match.group("primal_objective")),
                "dual_objective": float(match.group("dual_objective")),
                "primal_feasibility": float(match.group("primal_feasibility")),
                "dual_feasibility": float(match.group("dual_feasibility")),
                "gap_feasibility": float(match.group("gap_feasibility")),
                "mu": float(match.group("mu")),
                "solver_seconds": float(match.group("seconds")),
            }
    return latest


def parse_optimizer_total_time(stdout_path: Path) -> float | None:
    if not stdout_path.exists():
        return None
    for line in stdout_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped.startswith("- Total time"):
            continue
        value = stripped.split(":", 1)[1].strip()
        if value.endswith("s"):
            value = value[:-1]
        return float(value)
    return None


def write_row_label_map(model: Any, path: Path) -> None:
    labels: dict[str, dict[str, str]] = {}
    for row, label in enumerate(model.ub_labels):
        labels[f"c{row}"] = {"kind": "ub", "label": label}
    offset = len(model.ub_labels)
    for row, label in enumerate(model.eq_labels):
        labels[f"c{offset + row}"] = {"kind": "eq", "label": label}
    json_dump(path, labels)


def parse_iis_ilp(ilp_path: Path, row_label_path: Path) -> dict[str, Any]:
    row_labels = json_load(row_label_path) if row_label_path.exists() else {}
    constraints: list[dict[str, str]] = []
    seen: set[str] = set()
    row_pattern = re.compile(r"^\s*(c\d+)\s*:")
    for line in ilp_path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = row_pattern.match(line)
        if not match:
            continue
        row = match.group(1)
        if row in seen:
            continue
        seen.add(row)
        mapped = row_labels.get(row, {})
        constraints.append(
            {
                "row": row,
                "kind": str(mapped.get("kind", "unknown")),
                "label": str(mapped.get("label", row)),
            }
        )
    return {
        "ilp_path": str(ilp_path),
        "row_label_path": str(row_label_path),
        "constraint_count": len(constraints),
        "constraints": constraints,
    }


def read_runner_status(job: dict[str, Any]) -> dict[str, Any] | None:
    status_path = job.get("runner_status_path")
    if not status_path:
        return None
    path = Path(str(status_path))
    if not path.exists():
        return None
    return json_load(path)


def runner_command() -> int:
    payload = json.loads(os.environ["MINDOPT_JOB_PAYLOAD"])
    status_path = Path(payload["runner_status_path"])
    command = payload["command"]
    stdout_path = Path(payload["stdout_path"])
    stderr_path = Path(payload["stderr_path"])
    cwd = Path(payload["cwd"])
    env = os.environ.copy()
    env.update(payload.get("env", {}))

    json_dump(
        status_path,
        {
            "running": True,
            "returncode": None,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": None,
        },
    )
    with stdout_path.open("w", encoding="utf-8") as stdout:
        with stderr_path.open("w", encoding="utf-8") as stderr:
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdout=stdout,
                stderr=stderr,
            )
            returncode = proc.wait()
    json_dump(
        status_path,
        {
            "running": False,
            "returncode": returncode,
            "started_at": json_load(status_path).get("started_at"),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        },
    )
    return int(returncode)


def build_model(database_path: Path, start: date, horizon: int):
    from bill_agent.application import BillAgentService
    from bill_agent.china_holidays import DEFAULT_CHINA_CALENDAR
    from bill_agent.config import build_constraint_schedule, load_runtime_config
    from bill_agent.db import BillDatabase
    from bill_agent.lp import LPBuilder

    database = BillDatabase(database_path)
    accounting_start = start + timedelta(days=1)
    end = accounting_start + timedelta(days=horizon - 1)
    config = load_runtime_config(database)
    constraints = build_constraint_schedule(
        config,
        accounting_start,
        horizon,
        evaluation_end=end,
    )
    problem = BillAgentService(
        database,
        DEFAULT_CHINA_CALENDAR,
        objective_mode=config.objective_mode,
    ).build_problem_from_baseline(start, horizon, constraints)
    model = LPBuilder().build(problem)
    return problem, model, end, constraints


def command_start(args: argparse.Namespace) -> int:
    job_dir = args.job_dir.resolve()
    if job_dir.exists() and any(job_dir.iterdir()) and not args.force:
        raise SystemExit(f"job dir is not empty: {job_dir}")
    job_dir.mkdir(parents=True, exist_ok=True)

    database_path = args.database.resolve()
    standard_db = args.standard_db.resolve()
    submission = read_submission(job_dir)
    report_dir = Path(str(submission.get("report_dir", ""))).resolve() if submission.get("report_dir") else None
    if args.copy_input_to_standard:
        shutil.copy2(database_path, standard_db)

    start = date.fromisoformat(args.start)
    begin = time.perf_counter()
    problem, model, end, constraints = build_model(database_path, start, args.horizon_days)
    after_model = time.perf_counter()

    solve_dir = Path(tempfile.mkdtemp(prefix="bill_mindopt_job_")).resolve()
    mps_path = solve_dir / "model.mps"
    sol_path = mps_path.with_suffix(".sol")
    row_label_path = solve_dir / "row_labels.json"
    stdout_path = solve_dir / "mindopt.stdout.log"
    stderr_path = solve_dir / "mindopt.stderr.log"
    runner_status_path = solve_dir / "runner_status.json"

    import highspy
    from bill_agent.lp import LPSolver

    export_status = LPSolver._write_highs_mps(model, mps_path, highspy)
    if not mps_path.exists():
        raise SystemExit(f"MPS export failed: {export_status}")
    write_row_label_map(model, row_label_path)

    executable = Path(args.mindopt_executable)
    command = [
        str(executable),
        str(mps_path),
        f"MaxTime={args.max_time}",
        f"NumThreads={args.threads}",
        f"Method={args.method}",
        *default_extra_params(tuple(args.extra_param)),
        "LogToConsole=1",
        "--enable_file_output",
    ]
    env = os.environ.copy()
    job_env = {"MINDOPT_LICENSE_PATH": args.license_path}
    env["MINDOPT_JOB_PAYLOAD"] = json.dumps(
        {
            "command": command,
            "cwd": str(solve_dir),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "runner_status_path": str(runner_status_path),
            "env": job_env,
        },
        ensure_ascii=False,
    )
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "_run_mindopt_child"],
        cwd=solve_dir,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )

    payload = {
        "job_dir": str(job_dir),
        "solve_dir": str(solve_dir),
        "pid": proc.pid,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "database": str(database_path),
        "standard_db": str(standard_db),
        "report_dir": str(report_dir) if report_dir else None,
        "start": start.isoformat(),
        "accounting_start": (start + timedelta(days=1)).isoformat(),
        "end": end.isoformat(),
        "horizon_days": args.horizon_days,
        "mindopt_executable": str(executable),
        "command": command,
        "mps_path": str(mps_path),
        "row_label_path": str(row_label_path),
        "sol_path": str(sol_path),
        "stdout_path": str(stdout_path),
        "stderr_path": str(stderr_path),
        "runner_status_path": str(runner_status_path),
        "groups": len(problem.groups),
        "buy_families": len(problem.buy_families),
        "variables": model.index.size,
        "equalities": model.a_eq.shape[0],
        "inequalities": model.a_ub.shape[0],
        "nonzeros": model.a_eq.nnz + model.a_ub.nnz,
        "month_end_balance": {
            day.isoformat(): value for day, value in constraints.month_end_balance.items()
        },
        "build_export_seconds": time.perf_counter() - begin,
        "build_model_seconds": after_model - begin,
    }
    json_dump(job_dir / "job.json", payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    return 0


def command_status(args: argparse.Namespace) -> int:
    job = json_load(args.job_dir / "job.json")
    pid = int(job["pid"])
    sol_path = Path(job["sol_path"])
    runner_status = read_runner_status(job)
    if runner_status is None:
        running = process_alive(pid)
        source = "process"
        returncode = None
    else:
        running = bool(runner_status.get("running"))
        source = "runner_status"
        returncode = runner_status.get("returncode")
    status = {
        "job_dir": str(args.job_dir.resolve()),
        "pid": pid,
        "running": running,
        "process_state_source": source,
        "returncode": returncode,
        "runner_status": runner_status,
        "solution_exists": sol_path.exists(),
        "solution_status": parse_solution_status(sol_path),
        "latest_progress": parse_latest_progress(Path(job["stdout_path"])),
        "stdout_tail": tail(Path(job["stdout_path"]), args.tail),
        "stderr_tail": tail(Path(job["stderr_path"]), args.tail),
    }
    print(json.dumps(status, ensure_ascii=False, indent=2), flush=True)
    return 0


def command_stop(args: argparse.Namespace) -> int:
    job = json_load(args.job_dir / "job.json")
    pid = int(job["pid"])
    terminated = terminate_process(pid)
    status_path_text = job.get("runner_status_path")
    runner_status = read_runner_status(job) or {}
    if status_path_text:
        json_dump(
            Path(str(status_path_text)),
            {
                "running": False,
                "returncode": "terminated" if terminated else runner_status.get("returncode"),
                "started_at": runner_status.get("started_at"),
                "finished_at": datetime.now().isoformat(timespec="seconds"),
            },
        )
    print(
        json.dumps(
            {"pid": pid, "terminated": terminated, "job_dir": str(args.job_dir.resolve())},
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )
    return 0


def command_finalize(args: argparse.Namespace) -> int:
    from bill_agent.db import BillDatabase
    from bill_agent.lp import LPSolver

    job_path = args.job_dir / "job.json"
    job = json_load(job_path)
    sol_path = Path(job["sol_path"])
    if process_alive(int(job["pid"])) and not args.force:
        raise SystemExit("MindOpt process is still running; use --force only if you know it finished.")
    problem_status = parse_solution_status(sol_path)
    if problem_status != "OPTIMAL":
        raise SystemExit(f"MindOpt solution is not OPTIMAL: {problem_status}")

    begin = time.perf_counter()
    start = date.fromisoformat(job["start"])
    problem, model, end, _constraints = build_model(
        Path(job["database"]),
        start,
        int(job["horizon_days"]),
    )
    values, objective, _status = LPSolver._read_mindopt_solution(
        sol_path,
        model.index.size,
    )
    solve_seconds = parse_optimizer_total_time(Path(job["stdout_path"])) or 0.0
    solution = LPSolver._extract(
        model,
        values,
        -float((model.c @ values if objective is None else objective) + model.objective_constant),
    )
    total_buy = sum(solution.buys.values())
    total_sell = sum(solution.sells.values())
    terminal_cash = solution.cash.get(end, 0.0)

    standard_db = BillDatabase(Path(job["standard_db"]))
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
        solver="MindOpt detached job / IPM / 16 threads",
        solver_status="OPTIMAL",
        objective=float(solution.objective or 0.0),
        objective_mode=problem.objective_mode.value,
        total_buy=total_buy,
        total_sell=total_sell,
        terminal_cash=terminal_cash,
        group_count=len(problem.groups),
        buy_family_count=len(problem.buy_families),
        variable_count=model.index.size,
        equality_count=model.a_eq.shape[0],
        inequality_count=model.a_ub.shape[0],
        nonzero_count=model.a_eq.nnz + model.a_ub.nnz,
        solve_seconds=solve_seconds,
        total_seconds=time.perf_counter() - begin,
    )
    result = {
        "standard_db": job["standard_db"],
        "report_dir": job.get("report_dir"),
        "objective": solution.objective,
        "total_buy": total_buy,
        "total_sell": total_sell,
        "terminal_cash": terminal_cash,
        "solve_seconds": solve_seconds,
        "finalize_seconds": time.perf_counter() - begin,
    }
    if job.get("report_dir"):
        env = os.environ.copy()
        env["BILL_STANDARD_ANSWER_DB"] = str(job["standard_db"])
        env["BILL_DB_PATH"] = str(job["database"])
        env["BILL_STANDARD_ANSWER_OUT"] = str(job["report_dir"])
        report_script = ROOT / "scripts" / "build_standard_answer_report.py"
        completed = subprocess.run(
            [sys.executable, str(report_script)],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        result["report_returncode"] = completed.returncode
        result["report_stdout"] = completed.stdout.splitlines()
        result["report_stderr"] = completed.stderr.splitlines()
        if completed.returncode != 0:
            raise SystemExit(json.dumps(result, ensure_ascii=False, indent=2))
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0


def command_diagnose_iis(args: argparse.Namespace) -> int:
    job_path = args.job_dir / "job.json"
    job = json_load(job_path)
    sol_status = parse_solution_status(Path(job["sol_path"])) if job.get("sol_path") else None
    if sol_status not in {"INFEASIBLE", "INF_OR_UBD"} and not args.force:
        report = {
            "mindopt_status": sol_status or "UNKNOWN",
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "constraint_count": 0,
            "constraints": [],
            "skipped_reason": "IIS is only run for infeasible jobs unless --force is set.",
        }
        json_dump(args.job_dir / "iis_report.json", report)
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return 0

    try:
        import mindoptpy as mp
    except ImportError as exc:
        raise SystemExit(f"mindoptpy is required for IIS diagnostics: {exc}") from exc

    mps_path = Path(job["mps_path"])
    row_label_path = Path(job.get("row_label_path", ""))
    if not row_label_path.exists():
        start = date.fromisoformat(job["start"])
        _problem, model, _end, _constraints = build_model(
            Path(job["database"]),
            start,
            int(job["horizon_days"]),
        )
        row_label_path = Path(job["solve_dir"]) / "row_labels.json"
        write_row_label_map(model, row_label_path)
        job["row_label_path"] = str(row_label_path)
        json_dump(job_path, job)

    model = mp.Model("bill_iis")
    model.read(str(mps_path))
    model.optimize()
    status = str(getattr(model, "Status", "UNKNOWN"))
    ilp_path = args.job_dir / "iis.ilp"
    report_path = args.job_dir / "iis_report.json"
    if "INFEASIBLE" in status or "INF_OR_UBD" in status or args.force:
        model.computeIIS()
        model.write(str(ilp_path))
        report = parse_iis_ilp(ilp_path, row_label_path)
    else:
        report = {
            "ilp_path": str(ilp_path),
            "row_label_path": str(row_label_path),
            "constraint_count": 0,
            "constraints": [],
        }
    report["mindopt_status"] = status
    report["generated_at"] = datetime.now().isoformat(timespec="seconds")
    json_dump(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Detached MindOpt LP job runner")
    sub = parser.add_subparsers(dest="command", required=True)

    child = sub.add_parser("_run_mindopt_child")
    child.set_defaults(func=lambda _args: runner_command())

    start = sub.add_parser("start")
    start.add_argument("--database", type=Path, required=True)
    start.add_argument("--standard-db", type=Path, required=True)
    start.add_argument("--job-dir", type=Path, required=True)
    start.add_argument("--start", default="2024-12-31")
    start.add_argument("--horizon-days", type=int, required=True)
    start.add_argument("--mindopt-executable", default=DEFAULT_MINDOPT)
    start.add_argument("--license-path", default=r"D:\Program Files (x86)\mindopt")
    start.add_argument("--max-time", type=float, default=14400)
    start.add_argument("--threads", type=int, default=16)
    start.add_argument("--method", type=int, default=2)
    start.add_argument("--extra-param", action="append", default=[])
    start.add_argument("--copy-input-to-standard", action="store_true")
    start.add_argument("--force", action="store_true")
    start.set_defaults(func=command_start)

    status = sub.add_parser("status")
    status.add_argument("--job-dir", type=Path, required=True)
    status.add_argument("--tail", type=int, default=20)
    status.set_defaults(func=command_status)

    stop = sub.add_parser("stop")
    stop.add_argument("--job-dir", type=Path, required=True)
    stop.set_defaults(func=command_stop)

    finalize = sub.add_parser("finalize")
    finalize.add_argument("--job-dir", type=Path, required=True)
    finalize.add_argument("--force", action="store_true")
    finalize.set_defaults(func=command_finalize)

    diagnose = sub.add_parser("diagnose-iis")
    diagnose.add_argument("--job-dir", type=Path, required=True)
    diagnose.add_argument("--force", action="store_true")
    diagnose.set_defaults(func=command_diagnose_iis)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
