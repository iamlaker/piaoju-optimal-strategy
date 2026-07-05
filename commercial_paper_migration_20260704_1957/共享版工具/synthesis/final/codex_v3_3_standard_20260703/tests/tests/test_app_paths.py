import importlib
import sys
import types
import unittest
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from bill_agent.db import BillDatabase
from bill_agent.domain import Bill, BillType, Source


def import_app_without_streamlit():
    streamlit = types.ModuleType("streamlit")
    streamlit.cache_data = lambda *args, **kwargs: (lambda func: func)
    streamlit.session_state = {}
    sys.modules["streamlit"] = streamlit
    sys.modules.pop("bill_agent.app", None)
    return importlib.import_module("bill_agent.app")


class AppPathTests(unittest.TestCase):
    def test_default_standard_paths_prefer_181d_v2_outputs(self):
        module = import_app_without_streamlit()
        app_root = Path("D:/tmp/app").resolve()
        workspace_root = Path("D:/tmp/workspace").resolve()

        with patch.object(module, "APP_ROOT", app_root):
            with patch.object(module, "WORKSPACE_ROOT", workspace_root):
                with patch.object(Path, "exists", return_value=False):
                    report_dir = module.standard_report_dir()
                    db_path = module.standard_db_path()

        self.assertEqual(
            report_dir,
            app_root / "standard_answer" / "reports_181d_v2",
        )
        self.assertEqual(
            db_path,
            app_root / "data" / "strategy_1231_v2_reimport_181d_solutiontarget1.sqlite",
        )

    def test_baseline_overview_uses_current_database_opening_position(self):
        module = import_app_without_streamlit()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            db_path = Path(folder) / "overview.sqlite"
            database = BillDatabase(db_path)
            database.initialize()
            database.insert_bill(
                Bill(
                    bill_id="opening",
                    project_code=12501,
                    source=Source.DIRECT,
                    bill_type=BillType.SILVER,
                    face_value=100_000_000,
                    remaining_face_value=100_000_000,
                    buy_rate=0.02,
                    buy_date=date(2024, 12, 1),
                    issue_date=None,
                    contractual_maturity_date=date(2025, 3, 1),
                    adjusted_maturity_date=date(2025, 3, 1),
                    bill_weight=0.4,
                    initial_fair_value_change=1_000_000,
                )
            )
            database.insert_bill(
                Bill(
                    bill_id="future",
                    project_code=12501,
                    source=Source.DIRECT,
                    bill_type=BillType.SILVER,
                    face_value=900_000_000,
                    remaining_face_value=900_000_000,
                    buy_rate=0.05,
                    buy_date=date(2025, 1, 2),
                    issue_date=None,
                    contractual_maturity_date=date(2025, 4, 1),
                    adjusted_maturity_date=date(2025, 4, 1),
                    bill_weight=0.4,
                    initial_fair_value_change=9_000_000,
                )
            )

            overview = module.load_baseline_overview_from_db(
                str(db_path),
                db_path.stat().st_mtime_ns,
                date(2024, 12, 31),
            )
            del database

        self.assertEqual(overview["票据余额"], 1.0)
        self.assertEqual(overview["表内风险加权资产"], 0.4)
        self.assertEqual(overview["平均利率"], 2.0)
        self.assertEqual(overview["平均剩余天数"], 60.0)
        self.assertEqual(overview["期初浮盈"], 0.01)
        self.assertEqual(overview["数据源"], "当前SQLite")


if __name__ == "__main__":
    unittest.main()
