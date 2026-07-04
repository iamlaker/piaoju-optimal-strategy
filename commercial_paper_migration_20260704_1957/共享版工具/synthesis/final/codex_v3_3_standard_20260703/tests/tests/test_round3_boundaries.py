import unittest
from datetime import date, timedelta

from bill_agent.domain import BillType, Source
from bill_agent.lp import (
    ConstraintSchedule,
    LPBuilder,
    LPGroup,
    LPInput,
    LPSolver,
)
from bill_agent.validator import ReplayBill, ReplayTrade, ReplayValidator


class Round3BoundaryTests(unittest.TestCase):
    def test_zero_rates_are_valid_inputs(self):
        current = date(2026, 6, 1)
        group = LPGroup(
            group_id="zero-rate",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.0,
            initial_holding=10_000_000,
        )
        model = LPBuilder().build(
            LPInput(
                dates=[current],
                groups=[group],
                dr001={current: 0.0},
                market_rates={(current, "1M"): 0.0},
                constraints=ConstraintSchedule(
                    total_scale={current: 20_000_000},
                    daily_sell_limit={current: 10_000_000},
                ),
            )
        )
        solution = LPSolver().solve(model)
        self.assertTrue(solution.success, solution.message)
        self.assertIsNotNone(solution.objective)

    def test_c7_infeasibility_is_diagnostic_only(self):
        current = date(2026, 6, 30)
        group = LPGroup(
            group_id="ordinary",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 9, 1),
            buy_rate=0.02,
            initial_holding=10_000_000,
            is_key_sector=False,
        )
        solution = LPSolver().solve(
            LPBuilder().build(
                LPInput(
                    dates=[current],
                    groups=[group],
                    dr001={current: 0.01},
                    market_rates={(current, "3M"): 0.01},
                    constraints=ConstraintSchedule(
                        total_scale={current: 20_000_000},
                        key_sector_minimum={current: 1_000_000},
                    ),
                )
            )
        )
        self.assertFalse(solution.success)
        self.assertEqual(solution.buys, {})
        self.assertTrue(
            any(label.startswith("C7@") for label in solution.relaxations)
        )

    def test_off_balance_rwa_drops_on_actual_maturity_day(self):
        sale_day = date(2026, 6, 1)
        maturity_day = sale_day + timedelta(days=1)
        bill = ReplayBill(
            bill_id="sold-transfer-silver",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2026, 5, 1),
            adjusted_maturity_date=maturity_day,
        )
        result = ReplayValidator().replay(
            start=sale_day,
            end=maturity_day,
            bills=[bill],
            sales=[
                ReplayTrade(
                    decision_date=sale_day,
                    bill_id=bill.bill_id,
                    amount=10_000_000,
                    market_rate=0.01,
                )
            ],
            dr001={sale_day: 0.01, maturity_day: 0.01},
            market_rates={
                (sale_day, "ON"): 0.01,
                (maturity_day, "ON"): 0.01,
            },
            constraints=ConstraintSchedule(
                total_scale={sale_day: 20_000_000, maturity_day: 20_000_000},
                daily_sell_limit={sale_day: 10_000_000},
                off_balance_rwa_limit={
                    sale_day: 800_000,
                    maturity_day: 0,
                },
            ),
        )
        self.assertAlmostEqual(result.daily[0].off_balance_rwa, 800_000)
        self.assertEqual(result.daily[1].off_balance_rwa, 0)
        self.assertTrue(result.all_constraints_pass)

    def test_c5_counts_only_active_transfer_silver_buys(self):
        current = date(2026, 6, 1)
        direct = ReplayBill(
            bill_id="direct-commercial",
            project_code=12506,
            source=Source.DIRECT,
            bill_type=BillType.COMMERCIAL,
            face_value=10_000_000,
            buy_rate=0.02,
            buy_date=current,
            adjusted_maturity_date=date(2026, 7, 1),
        )
        passive_transfer = ReplayBill(
            bill_id="passive-transfer-commercial",
            project_code=12602,
            source=Source.TRANSFER,
            bill_type=BillType.COMMERCIAL,
            face_value=10_000_000,
            buy_rate=0.02,
            buy_date=current,
            adjusted_maturity_date=date(2026, 7, 1),
        )
        active = ReplayBill(
            bill_id="active-transfer-silver",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=1_000_000,
            buy_rate=0.02,
            buy_date=current,
            adjusted_maturity_date=date(2026, 7, 1),
        )
        result = ReplayValidator().replay(
            start=current,
            end=current,
            bills=[direct, passive_transfer, active],
            sales=[],
            dr001={current: 0.01},
            market_rates={(current, "1M"): 0.01},
            constraints=ConstraintSchedule(
                total_scale={current: 30_000_000},
                daily_buy_limit={current: 1_000_000},
            ),
        )
        self.assertEqual(result.daily[0].active_silver_buy, 1_000_000)
        self.assertTrue(result.all_constraints_pass)


if __name__ == "__main__":
    unittest.main()
