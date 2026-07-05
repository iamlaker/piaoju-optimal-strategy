"""Solver job registry shared by Streamlit and MindOpt runner scripts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence


@dataclass(frozen=True, slots=True)
class JobSubmission:
    database: Path
    standard_db: Path
    report_dir: Path
    horizon_days: int
    start_date: str = "2024-12-31"
    evaluation_end: str | None = None
    max_time: float = 14400.0
    threads: int = 16
    method: int = 2


@dataclass(frozen=True, slots=True)
class SolverJob:
    job_id: str
    job_dir: Path
    status: str
    horizon_days: int | None
    standard_db: Path | None
    report_dir: Path | None
    start_date: str | None = None
    accounting_start: str | None = None
    evaluation_end: str | None = None
    submitted_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    process_id: int | None = None
    latest_progress: dict[str, Any] | None = None


def _json_load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _json_load_optional(path: Path) -> dict[str, Any] | None:
    try:
        return _json_load(path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _json_dump(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _solution_status(sol_path: Path | None) -> str | None:
    if sol_path is None or not sol_path.exists():
        return None
    for line in sol_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("PROBLEM STATUS"):
            return stripped.split(":", 1)[1].strip()
    return None


def _runner_status(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.exists():
        return None
    return _json_load_optional(path)


def selected_job_paths(job_dir: Path) -> tuple[Path | None, Path | None]:
    metadata_path = job_dir / "job.json"
    if not metadata_path.exists():
        metadata_path = job_dir / "submission.json"
    if not metadata_path.exists():
        return None, None
    metadata = _json_load_optional(metadata_path)
    if metadata is None:
        return None, None
    standard_db = metadata.get("standard_db")
    report_dir = metadata.get("report_dir")
    return (
        Path(standard_db) if standard_db else None,
        Path(report_dir) if report_dir else None,
    )


def _job_from_dir(job_dir: Path) -> SolverJob | None:
    job_path = job_dir / "job.json"
    submission_path = job_dir / "submission.json"
    if job_path.exists():
        job = _json_load_optional(job_path)
        if job is None:
            return None
        runner = _runner_status(
            Path(job["runner_status_path"]) if job.get("runner_status_path") else None
        )
        status = _solution_status(Path(job["sol_path"]) if job.get("sol_path") else None)
        if status is None and runner:
            status = "RUNNING" if runner.get("running") else f"EXIT_{runner.get('returncode')}"
        return SolverJob(
            job_id=job_dir.name,
            job_dir=job_dir,
            status=status or "UNKNOWN",
            horizon_days=job.get("horizon_days"),
            standard_db=Path(job["standard_db"]) if job.get("standard_db") else None,
            report_dir=Path(job["report_dir"]) if job.get("report_dir") else None,
            start_date=job.get("start"),
            accounting_start=job.get("accounting_start"),
            evaluation_end=job.get("end"),
            submitted_at=(_json_load_optional(submission_path) or {}).get("submitted_at") if submission_path.exists() else None,
            started_at=job.get("started_at"),
            finished_at=runner.get("finished_at") if runner else None,
            process_id=job.get("pid"),
        )
    if submission_path.exists():
        submission = _json_load_optional(submission_path)
        if submission is None:
            return None
        return SolverJob(
            job_id=job_dir.name,
            job_dir=job_dir,
            status=submission.get("status", "SUBMITTED"),
            horizon_days=submission.get("horizon_days"),
            standard_db=Path(submission["standard_db"]) if submission.get("standard_db") else None,
            report_dir=Path(submission["report_dir"]) if submission.get("report_dir") else None,
            start_date=submission.get("start_date"),
            evaluation_end=submission.get("evaluation_end"),
            submitted_at=submission.get("submitted_at"),
            process_id=submission.get("process_id"),
        )
    return None


def list_solver_jobs(jobs_root: Path) -> list[SolverJob]:
    if not jobs_root.exists():
        return []
    jobs = [
        job
        for child in jobs_root.iterdir()
        if child.is_dir()
        for job in [_job_from_dir(child)]
        if job is not None
    ]
    return sorted(
        jobs,
        key=lambda job: job.submitted_at or job.started_at or job.job_id,
        reverse=True,
    )


def displayable_solver_jobs(jobs: Sequence[SolverJob]) -> list[SolverJob]:
    """Jobs with both persisted SQLite output and generated reports."""

    return [
        job
        for job in jobs
        if job.standard_db is not None
        and job.standard_db.exists()
        and job.report_dir is not None
        and job.report_dir.exists()
    ]


def submit_solver_job(
    app_root: Path,
    submission: JobSubmission,
    *,
    now_text: str | None = None,
) -> SolverJob:
    now = datetime.now()
    timestamp = now_text or now.strftime("%Y%m%d_%H%M%S")
    job_id = f"mindopt_{timestamp}_{submission.horizon_days}d"
    job_dir = app_root / "jobs" / job_id
    job_dir.mkdir(parents=True, exist_ok=False)
    standard_db = submission.standard_db
    report_dir = submission.report_dir
    payload = {
        "job_id": job_id,
        "status": "SUBMITTED",
        "database": str(submission.database),
        "standard_db": str(standard_db),
        "report_dir": str(report_dir),
        "horizon_days": submission.horizon_days,
        "start_date": submission.start_date,
        "evaluation_end": submission.evaluation_end,
        "submitted_at": now.isoformat(timespec="seconds"),
    }
    _json_dump(job_dir / "submission.json", payload)

    command = [
        sys.executable,
        str(app_root / "scripts" / "mindopt_job_runner.py"),
        "start",
        "--database",
        str(submission.database),
        "--standard-db",
        str(standard_db),
        "--job-dir",
        str(job_dir),
        "--start",
        submission.start_date,
        "--horizon-days",
        str(submission.horizon_days),
        "--max-time",
        str(submission.max_time),
        "--threads",
        str(submission.threads),
        "--method",
        str(submission.method),
        "--copy-input-to-standard",
    ]
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    proc = subprocess.Popen(
        command,
        cwd=app_root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    payload["process_id"] = proc.pid
    _json_dump(job_dir / "submission.json", payload)
    return SolverJob(
        job_id=job_id,
        job_dir=job_dir,
        status="SUBMITTED",
        horizon_days=submission.horizon_days,
        standard_db=standard_db,
        report_dir=report_dir,
        submitted_at=payload["submitted_at"],
        process_id=proc.pid,
    )
