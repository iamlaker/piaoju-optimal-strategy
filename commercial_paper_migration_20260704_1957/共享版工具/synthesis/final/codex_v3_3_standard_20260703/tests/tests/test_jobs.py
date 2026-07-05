import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bill_agent.jobs import (
    JobSubmission,
    displayable_solver_jobs,
    list_solver_jobs,
    selected_job_paths,
    submit_solver_job,
)


class SolverJobTests(unittest.TestCase):
    def test_list_solver_jobs_includes_pending_and_completed_jobs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pending = root / "jobs" / "mindopt_20260705_120000_181d"
            pending.mkdir(parents=True)
            (pending / "submission.json").write_text(
                json.dumps(
                    {
                        "job_id": pending.name,
                        "status": "SUBMITTED",
                        "horizon_days": 181,
                        "database": "data/input.sqlite",
                        "standard_db": "data/result.sqlite",
                        "report_dir": "standard_answer/reports_job",
                        "submitted_at": "2026-07-05T12:00:00",
                    }
                ),
                encoding="utf-8",
            )

            completed = root / "jobs" / "mindopt_done"
            completed.mkdir()
            solve_dir = completed / "solve"
            solve_dir.mkdir()
            sol_path = solve_dir / "model.sol"
            sol_path.write_text("PROBLEM STATUS   : OPTIMAL\n", encoding="utf-8")
            (solve_dir / "runner_status.json").write_text(
                json.dumps({"running": False, "returncode": 0}),
                encoding="utf-8",
            )
            (completed / "job.json").write_text(
                json.dumps(
                    {
                        "job_dir": str(completed),
                        "pid": 100,
                        "started_at": "2026-07-05T12:01:00",
                        "horizon_days": 31,
                        "standard_db": "data/done.sqlite",
                        "report_dir": "standard_answer/reports_done",
                        "runner_status_path": str(solve_dir / "runner_status.json"),
                        "sol_path": str(sol_path),
                    }
                ),
                encoding="utf-8",
            )

            jobs = list_solver_jobs(root / "jobs")

        self.assertEqual([job.job_id for job in jobs], ["mindopt_done", pending.name])
        self.assertEqual(jobs[0].status, "OPTIMAL")
        self.assertEqual(jobs[1].status, "SUBMITTED")

    def test_list_solver_jobs_skips_unreadable_legacy_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            broken = root / "jobs" / "bad_legacy"
            broken.mkdir(parents=True)
            (broken / "job.json").write_text('{"standard_db": "D:\\bad\\s"}', encoding="utf-8")
            valid = root / "jobs" / "valid"
            valid.mkdir()
            (valid / "submission.json").write_text(
                json.dumps(
                    {
                        "status": "SUBMITTED",
                        "horizon_days": 31,
                        "standard_db": "data/result.sqlite",
                    }
                ),
                encoding="utf-8",
            )

            jobs = list_solver_jobs(root / "jobs")

        self.assertEqual([job.job_id for job in jobs], ["valid"])

    def test_selected_job_paths_use_job_specific_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            job_dir = Path(folder) / "jobs" / "mindopt_done"
            job_dir.mkdir(parents=True)
            (job_dir / "job.json").write_text(
                json.dumps(
                    {
                        "standard_db": "data/job.sqlite",
                        "report_dir": "standard_answer/reports_job",
                    }
                ),
                encoding="utf-8",
            )

            db_path, report_dir = selected_job_paths(job_dir)

        self.assertEqual(db_path, Path("data/job.sqlite"))
        self.assertEqual(report_dir, Path("standard_answer/reports_job"))

    def test_displayable_solver_jobs_requires_db_and_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            incomplete = root / "jobs" / "mindopt_91d"
            incomplete.mkdir(parents=True)
            (incomplete / "job.json").write_text(
                json.dumps(
                    {
                        "standard_db": str(root / "data" / "missing.sqlite"),
                        "horizon_days": 91,
                    }
                ),
                encoding="utf-8",
            )
            complete = root / "jobs" / "mindopt_181d"
            complete.mkdir()
            db_path = root / "data" / "result.sqlite"
            report_dir = root / "standard_answer" / "reports"
            db_path.parent.mkdir(parents=True)
            report_dir.mkdir(parents=True)
            db_path.write_text("", encoding="utf-8")
            (complete / "job.json").write_text(
                json.dumps(
                    {
                        "standard_db": str(db_path),
                        "report_dir": str(report_dir),
                        "horizon_days": 181,
                    }
                ),
                encoding="utf-8",
            )

            jobs = displayable_solver_jobs(list_solver_jobs(root / "jobs"))

        self.assertEqual([job.job_id for job in jobs], ["mindopt_181d"])

    def test_submit_solver_job_launches_background_start_process(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            captured = {}

            class FakePopen:
                pid = 12345

                def __init__(self, command, **kwargs):
                    captured["command"] = command
                    captured["kwargs"] = kwargs

            submission = JobSubmission(
                database=root / "data" / "input.sqlite",
                standard_db=root / "data" / "result.sqlite",
                report_dir=root / "standard_answer" / "reports_job",
                horizon_days=181,
                start_date="2024-12-31",
            )
            with patch("bill_agent.jobs.subprocess.Popen", FakePopen):
                job = submit_solver_job(root, submission, now_text="20260705_120000")

            self.assertEqual(job.status, "SUBMITTED")
            self.assertEqual(job.process_id, 12345)
            self.assertIn("mindopt_job_runner.py", " ".join(captured["command"]))
            self.assertIn("start", captured["command"])
            self.assertTrue((root / "jobs" / job.job_id / "submission.json").exists())


if __name__ == "__main__":
    unittest.main()
