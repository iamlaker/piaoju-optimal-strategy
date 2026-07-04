import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from bill_agent.db import BillDatabase
from bill_agent.domain import Bill, BillType, Source


APP = Path(__file__).parents[2] / "src" / "bill_agent" / "app.py"


class StreamlitAppTests(unittest.TestCase):
    def test_future_strategy_shows_standard_answer(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "standard.sqlite"
            db = BillDatabase(database)
            db.initialize()
            decision = date(2025, 1, 2)
            end = date(2025, 6, 30)
            db.record_solver_plan(
                decision_date=decision,
                buys={(decision, "ACTIVE|2025-01-02|6M"): 100_000_000},
                sells={},
                holdings={},
                cash={decision: 50_000_000},
                constraint_margins={},
                shadow_prices={},
            )
            db.record_standard_answer(
                decision_date=decision,
                evaluation_end=end,
                solver="MindOpt 2.3.0 / IPM / 16 threads",
                solver_status="OPTIMAL",
                objective=743_167_394.05,
                total_buy=428_218_172_695.25,
                total_sell=1_415_179_638_008.67,
                terminal_cash=445_289_087_982.05,
                group_count=37_115,
                buy_family_count=720,
                variable_count=2_257_535,
                equality_count=333_030,
                inequality_count=1_924_184,
                nonzero_count=15_020_697,
                solve_seconds=1_815.38,
                total_seconds=1_884.11,
            )
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=30).run()
                app.sidebar.radio[0].set_value("未来最优策略").run()
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(
                any(
                    "180天最优策略已完成精确求解" in markdown.value
                    for markdown in app.markdown
                )
            )
            self.assertTrue(
                any(metric.label == "综合收益（万元）" for metric in app.metric)
            )

    def test_overview_uses_observation_date_not_all_future_inflows(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "overview.sqlite"
            db = BillDatabase(database)
            db.initialize()
            db.insert_bill(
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
                    adjusted_maturity_date=date(2025, 3, 3),
                )
            )
            db.insert_bill(
                Bill(
                    bill_id="future",
                    project_code=12501,
                    source=Source.DIRECT,
                    bill_type=BillType.SILVER,
                    face_value=900_000_000,
                    remaining_face_value=900_000_000,
                    buy_rate=0.02,
                    buy_date=date(2025, 1, 2),
                    issue_date=None,
                    contractual_maturity_date=date(2025, 4, 1),
                    adjusted_maturity_date=date(2025, 4, 1),
                )
            )
            db.record_portfolio_snapshot(date(2024, 12, 31))
            db.upsert_actual_daily_balances(
                [
                    (
                        date(2024, 12, 31),
                        12501,
                        100_000_000,
                        10_000_000,
                        5_000_000,
                        "actual.xlsx",
                    )
                ]
            )
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=15).run()
                self.assertEqual(app.metric[0].value, "1.00")
                self.assertEqual(app.metric[3].value, "9.00")
                app.sidebar.radio[0].set_value("未来最优策略").run()
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(
                any(
                    heading.value == "实际规模回溯"
                    for heading in app.subheader
                )
            )

    def test_eight_pages_and_parameter_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "web.sqlite"
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=15).run()
                self.assertEqual(len(app.exception), 0)
                self.assertEqual(app.title[0].value, "经营总览")

                app.sidebar.radio[0].set_value("场景配置与跑批").run()
                app.button[0].click().run()
                self.assertEqual(len(app.exception), 0)
                self.assertEqual(len(app.success), 1)

                for page in (
                    "市场与自然现金流",
                    "资产底盘",
                    "未来最优策略",
                    "约束与应急",
                    "收益与归因",
                    "执行与审计",
                ):
                    app.sidebar.radio[0].set_value(page).run()
                    self.assertEqual(len(app.exception), 0, page)
                    self.assertEqual(app.title[0].value, page)

            connection = BillDatabase(database).connect()
            try:
                count = connection.execute(
                    "SELECT COUNT(*) FROM constraints"
                ).fetchone()[0]
            finally:
                connection.close()
            self.assertGreaterEqual(count, 7)


if __name__ == "__main__":
    unittest.main()
