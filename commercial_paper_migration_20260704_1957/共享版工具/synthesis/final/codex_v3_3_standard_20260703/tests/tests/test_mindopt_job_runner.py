import importlib
import contextlib
import io
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch


class MindOptJobRunnerTests(unittest.TestCase):
    def test_import_does_not_require_solver_dependencies(self):
        sys.modules.pop("scripts.mindopt_job_runner", None)
        sys.modules.pop("bill_agent.application", None)
        sys.modules.pop("bill_agent.lp", None)

        real_import = __import__

        def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "scipy" or name.startswith("scipy."):
                raise ModuleNotFoundError("No module named 'scipy'")
            return real_import(name, globals, locals, fromlist, level)

        with patch("builtins.__import__", side_effect=guarded_import):
            module = importlib.import_module("scripts.mindopt_job_runner")

        self.assertTrue(hasattr(module, "command_status"))

    def test_status_uses_runner_status_without_process_lookup(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            job_dir = Path(folder)
            stdout_path = job_dir / "mindopt.stdout.log"
            stderr_path = job_dir / "mindopt.stderr.log"
            sol_path = job_dir / "model.sol"
            stdout_path.write_text("line 1\n", encoding="utf-8")
            stderr_path.write_text("", encoding="utf-8")
            module.json_dump(
                job_dir / "runner_status.json",
                {"running": True, "returncode": None, "started_at": "2026-07-05T12:00:00"},
            )
            module.json_dump(
                job_dir / "job.json",
                {
                    "pid": 123456,
                    "sol_path": str(sol_path),
                    "stdout_path": str(stdout_path),
                    "stderr_path": str(stderr_path),
                    "runner_status_path": str(job_dir / "runner_status.json"),
                },
            )

            output = io.StringIO()
            with patch.object(module, "process_alive", side_effect=AssertionError):
                with contextlib.redirect_stdout(output):
                    module.command_status(Namespace(job_dir=job_dir, tail=10))

            status = json.loads(output.getvalue())

        self.assertTrue(status["running"])
        self.assertEqual(status["process_state_source"], "runner_status")

    def test_status_reports_latest_solver_progress(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            job_dir = Path(folder)
            stdout_path = job_dir / "mindopt.stdout.log"
            stderr_path = job_dir / "mindopt.stderr.log"
            sol_path = job_dir / "model.sol"
            stdout_path.write_text(
                "Presolver started.\n"
                "Simplex method started.\n"
                "       527200    -6.83484e+07      4.0861e-03      0.0000e+00   870.39s    pushes: P(0) D(480763)\n",
                encoding="utf-8",
            )
            stderr_path.write_text("", encoding="utf-8")
            module.json_dump(
                job_dir / "job.json",
                {
                    "pid": 123456,
                    "sol_path": str(sol_path),
                    "stdout_path": str(stdout_path),
                    "stderr_path": str(stderr_path),
                },
            )

            output = io.StringIO()
            with patch.object(module, "process_alive", return_value=False):
                with contextlib.redirect_stdout(output):
                    module.command_status(Namespace(job_dir=job_dir, tail=10))

            status = json.loads(output.getvalue())

        self.assertEqual(status["latest_progress"]["phase"], "Simplex")
        self.assertEqual(status["latest_progress"]["iteration"], 527200)
        self.assertEqual(status["latest_progress"]["solver_seconds"], 870.39)

    def test_status_reports_latest_ipm_progress(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            job_dir = Path(folder)
            stdout_path = job_dir / "mindopt.stdout.log"
            stderr_path = job_dir / "mindopt.stderr.log"
            sol_path = job_dir / "model.sol"
            stdout_path.write_text(
                "Interior point method started.\n"
                " Iter         PrimObj         DualObj PrimFea DualFea  GapFea      Mu   Time\n"
                "   68 -6.83483524e+07 -6.83483528e+07 4.5e-13 7.4e-16 6.3e-09 9.7e-11  226.3s\n",
                encoding="utf-8",
            )
            stderr_path.write_text("", encoding="utf-8")
            module.json_dump(
                job_dir / "job.json",
                {
                    "pid": 123456,
                    "sol_path": str(sol_path),
                    "stdout_path": str(stdout_path),
                    "stderr_path": str(stderr_path),
                },
            )

            output = io.StringIO()
            with patch.object(module, "process_alive", return_value=False):
                with contextlib.redirect_stdout(output):
                    module.command_status(Namespace(job_dir=job_dir, tail=10))

            status = json.loads(output.getvalue())

        self.assertEqual(status["latest_progress"]["phase"], "IPM")
        self.assertEqual(status["latest_progress"]["iteration"], 68)
        self.assertEqual(status["latest_progress"]["gap_feasibility"], 6.3e-09)
        self.assertEqual(status["latest_progress"]["solver_seconds"], 226.3)

    def test_parse_optimizer_total_time(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            stdout_path = Path(folder) / "mindopt.stdout.log"
            stdout_path.write_text(
                "Optimizer summary.\n"
                " - Optimizer used     : Interior point method\n"
                " - Optimizer status   : OPTIMAL\n"
                " - Total time         : 298.985s\n",
                encoding="utf-8",
            )

            self.assertEqual(module.parse_optimizer_total_time(stdout_path), 298.985)

    def test_default_mindopt_params_request_primal_dual_solution(self):
        module = importlib.import_module("scripts.mindopt_job_runner")

        self.assertIn("SolutionTarget=1", module.default_extra_params(()))

    def test_user_extra_params_override_default_solution_target(self):
        module = importlib.import_module("scripts.mindopt_job_runner")

        params = module.default_extra_params(("SolutionTarget=0", "Presolve=2"))

        self.assertEqual(params.count("SolutionTarget=1"), 0)
        self.assertIn("SolutionTarget=0", params)
        self.assertIn("Presolve=2", params)

    def test_stop_marks_runner_status_when_process_terminates(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            job_dir = Path(folder)
            status_path = job_dir / "runner_status.json"
            module.json_dump(
                job_dir / "job.json",
                {
                    "pid": 123456,
                    "runner_status_path": str(status_path),
                },
            )
            module.json_dump(
                status_path,
                {
                    "running": True,
                    "returncode": None,
                    "started_at": "2026-07-05T12:00:00",
                    "finished_at": None,
                },
            )

            with patch.object(module, "terminate_process", return_value=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    module.command_stop(Namespace(job_dir=job_dir))

            status = module.json_load(status_path)

        self.assertFalse(status["running"])
        self.assertEqual(status["returncode"], "terminated")

    def test_write_row_label_map_uses_highs_row_order(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        model = type(
            "Model",
            (),
            {
                "ub_labels": ["C1@2025-01-01", "C5@2025-01-01"],
                "eq_labels": ["C2@2025-01-31"],
            },
        )()
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "row_labels.json"

            module.write_row_label_map(model, output)

            labels = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(labels["c0"], {"kind": "ub", "label": "C1@2025-01-01"})
        self.assertEqual(labels["c2"], {"kind": "eq", "label": "C2@2025-01-31"})

    def test_parse_iis_ilp_maps_rows_to_business_labels(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ilp = root / "iis.ilp"
            labels = root / "row_labels.json"
            ilp.write_text(
                "Subject To\n"
                " c0: x0 <= 1\n"
                " c2: x0 >= 2\n"
                "Bounds\n"
                " x0 >= 0\n"
                "End\n",
                encoding="utf-8",
            )
            labels.write_text(
                json.dumps(
                    {
                        "c0": {"kind": "ub", "label": "C1@2025-01-01"},
                        "c2": {"kind": "eq", "label": "C2@2025-01-31"},
                    }
                ),
                encoding="utf-8",
            )

            report = module.parse_iis_ilp(ilp, labels)

        self.assertEqual(
            report["constraints"],
            [
                {"row": "c0", "kind": "ub", "label": "C1@2025-01-01"},
                {"row": "c2", "kind": "eq", "label": "C2@2025-01-31"},
            ],
        )

    def test_diagnose_iis_skips_optimal_solution_without_rereading_model(self):
        module = importlib.import_module("scripts.mindopt_job_runner")
        with tempfile.TemporaryDirectory() as folder:
            job_dir = Path(folder)
            sol_path = job_dir / "model.sol"
            sol_path.write_text("PROBLEM STATUS   : OPTIMAL\n", encoding="utf-8")
            module.json_dump(
                job_dir / "job.json",
                {
                    "pid": 123456,
                    "sol_path": str(sol_path),
                    "mps_path": str(job_dir / "model.mps"),
                    "row_label_path": str(job_dir / "row_labels.json"),
                },
            )

            output = io.StringIO()
            with patch.dict("sys.modules", {"mindoptpy": None}):
                with contextlib.redirect_stdout(output):
                    module.command_diagnose_iis(Namespace(job_dir=job_dir, force=False))

            report = json.loads(output.getvalue())

        self.assertEqual(report["mindopt_status"], "OPTIMAL")
        self.assertEqual(report["constraint_count"], 0)
        self.assertIn("skipped_reason", report)


if __name__ == "__main__":
    unittest.main()
