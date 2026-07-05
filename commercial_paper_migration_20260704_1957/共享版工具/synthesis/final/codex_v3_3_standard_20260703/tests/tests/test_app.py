import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from bill_agent.app import clean_daily_view, load_daily_summary
from bill_agent.db import BillDatabase


APP = Path(__file__).parents[2] / "src" / "bill_agent" / "app.py"


class StreamlitAppTests(unittest.TestCase):
    def test_clean_daily_view_uses_cumulative_bill_interest_expense(self):
        daily = load_daily_summary()
        cleaned = clean_daily_view(daily)

        self.assertAlmostEqual(
            cleaned.iloc[-1]["cum_bill_interest_expense"],
            daily.iloc[-1, 19],
            places=6,
        )
        self.assertNotAlmostEqual(
            cleaned.iloc[-1]["cum_bill_interest_expense"],
            daily.iloc[-1, 26],
            places=6,
        )

    def test_future_overview_default_page_renders(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "overview.sqlite"
            BillDatabase(database).initialize()
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=30).run()
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(
                any("票据策略驾驶舱" in item.value for item in app.markdown)
            )
            overview_html = "\n".join(str(item.value) for item in app.markdown)
            self.assertIn("future-overview-grid", overview_html)
            self.assertIn("future-section route-section", overview_html)
            self.assertIn("future-section income-section", overview_html)
            self.assertIn("基准日平均利率", overview_html)
            self.assertIn("目标日 RWA", overview_html)
            self.assertIn("目标日平均利率", overview_html)
            self.assertIn("income-card-grid", overview_html)
            self.assertIn("income-card-main", overview_html)
            self.assertIn("票据利息收入", overview_html)
            self.assertIn("票据买卖价差", overview_html)
            self.assertIn("票据利息支出", overview_html)
            self.assertIn("票据浮盈变化", overview_html)
            self.assertIn("资金利息收入", overview_html)
            self.assertIn("资金利息支出", overview_html)
            self.assertIn("综合收益", overview_html)
            self.assertIn('div[data-testid="stVegaLiteChart"] svg', overview_html)
            self.assertNotIn('<div class="chart-card"><h3>未来经营路线总览</h3>', overview_html)
            self.assertNotIn('<div class="chart-card"><h3>收益情况</h3>', overview_html)
            self.assertNotIn("未来每天怎么做", overview_html)
            self.assertFalse(any(item.label == "未来每天怎么做展示方式" for item in app.radio))

    def test_future_detail_page_renders(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "detail.sqlite"
            BillDatabase(database).initialize()
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=30).run()
                app.sidebar.radio[1].set_value("详细展示").run()
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(any("详细展示" in item.value for item in app.markdown))

    def test_console_can_save_parameters(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "web.sqlite"
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=30).run()
                app.sidebar.radio[1].set_value("控制台").run()
                app.button[0].click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(app.success), 1)

    def test_past_module_pages_render(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "past.sqlite"
            BillDatabase(database).initialize()
            with patch.dict(os.environ, {"BILL_AGENT_DB": str(database)}):
                app = AppTest.from_file(APP, default_timeout=30).run()
                app.sidebar.radio[0].set_value("站在过去看现在").run()
                for page in ("三策略对比", "假设 vs 实际", "归因复盘"):
                    app.sidebar.radio[1].set_value(page).run()
                    self.assertEqual(len(app.exception), 0, page)


if __name__ == "__main__":
    unittest.main()
