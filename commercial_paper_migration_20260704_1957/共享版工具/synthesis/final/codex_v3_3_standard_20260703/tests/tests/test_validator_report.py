import tempfile
import unittest
from datetime import date
from pathlib import Path

from bill_agent.domain import BillType, Source
from bill_agent.lp import ConstraintSchedule
from bill_agent.report import ExcelReportWriter
from bill_agent.validator import ReplayBill, ReplayTrade, ReplayValidator


class ValidatorReportTests(unittest.TestCase):
    def test_replay_uses_actual_buy_rate_and_sold_day_has_no_interest(self):
        bill = ReplayBill(
            bill_id="b1",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=100_000_000,
            buy_rate=0.02,
            buy_date=date(2026, 6, 1),
            adjusted_maturity_date=date(2026, 9, 1),
        )
        trade = ReplayTrade(
            decision_date=date(2026, 6, 2),
            bill_id="b1",
            amount=100_000_000,
            market_rate=0.015,
        )
        days = [date(2026, 6, 1), date(2026, 6, 2)]
        result = ReplayValidator().replay(
            start=days[0],
            end=days[-1],
            bills=[bill],
            sales=[trade],
            dr001={day: 0.01 for day in days},
            market_rates={
                (date(2026, 6, 1), "3M"): 0.015,
                (date(2026, 6, 2), "3M"): 0.015,
            },
            constraints=ConstraintSchedule(
                total_scale={day: 200_000_000 for day in days},
                daily_buy_limit={days[0]: 100_000_000},
                daily_sell_limit={days[1]: 100_000_000},
            ),
        )
        self.assertAlmostEqual(
            result.interest_income,
            100_000_000 * 0.02 / 360,
        )
        self.assertEqual(result.daily[1].interest_income, 0)
        self.assertGreater(result.non_interest_income, 0)
        self.assertTrue(result.all_constraints_pass)

    def test_replay_allows_commercial_transfer_sale(self):
        current = date(2025, 1, 2)
        bill = ReplayBill(
            bill_id="commercial-transfer",
            project_code=12602,
            source=Source.TRANSFER,
            bill_type=BillType.COMMERCIAL,
            face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2025, 1, 1),
            adjusted_maturity_date=date(2025, 2, 1),
        )
        sale = ReplayTrade(
            decision_date=current,
            bill_id=bill.bill_id,
            amount=1_000_000,
            market_rate=0.015,
        )
        result = ReplayValidator().replay(
            start=current,
            end=current,
            bills=[bill],
            sales=[sale],
            dr001={current: 0.01},
            market_rates={(current, "1M"): 0.015},
            constraints=ConstraintSchedule(
                total_scale={current: 100_000_000},
                daily_sell_limit={current: 1_000_000},
            ),
        )
        self.assertTrue(result.all_constraints_pass)
        self.assertEqual(result.daily[0].total_sell, 1_000_000)
        self.assertEqual(result.daily[0].off_balance_rwa, 400_000)

    def test_excel_report_has_required_sheets(self):
        current = date(2026, 6, 1)
        result = ReplayValidator().replay(
            start=current,
            end=current,
            bills=[],
            sales=[],
            dr001={current: 0.01},
            market_rates={},
            constraints=ConstraintSchedule(total_scale={current: 1}),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "report.xlsx"
            ExcelReportWriter().write(
                path,
                trades=[],
                fund_flows=[],
                replay=result,
            )
            from openpyxl import load_workbook

            workbook = load_workbook(path, read_only=True)
            try:
                self.assertEqual(
                    workbook.sheetnames,
                    [
                        "买卖流水",
                        "资金流水",
                        "每日汇总",
                        "约束校验",
                        "收益归因",
                        "计划实际桥接",
                    ],
                )
            finally:
                workbook.close()


if __name__ == "__main__":
    unittest.main()
