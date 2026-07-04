import unittest
from datetime import date

from bill_agent.approximation import ApproximationConfig, compress_problem
from bill_agent.domain import BillType, Source
from bill_agent.lp import ConstraintSchedule, LPGroup, LPInput


class ApproximationTests(unittest.TestCase):
    def test_keeps_one_basis_point_rates_and_merges_maturity_period(self):
        current = date(2025, 1, 2)
        first = LPGroup(
            group_id="a",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2025, 3, 4),
            buy_rate=0.0123,
            initial_holding=100,
        )
        second = LPGroup(
            group_id="b",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2025, 3, 8),
            buy_rate=0.0124,
            initial_holding=100,
        )
        problem = LPInput(
            dates=[current],
            groups=[first, second],
            dr001={current: 0.01},
            market_rates={(current, "2M"): 0.01},
            constraints=ConstraintSchedule(total_scale={current: 1_000}),
        )

        compressed = compress_problem(
            problem,
            ApproximationConfig("five_period"),
        )

        self.assertEqual(len(compressed.groups), 2)
        self.assertEqual(
            sorted(round(group.buy_rate * 10_000) for group in compressed.groups),
            [123, 124],
        )
        self.assertEqual(
            {group.maturity_date for group in compressed.groups},
            {date(2025, 3, 10)},
        )


if __name__ == "__main__":
    unittest.main()
