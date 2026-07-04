import unittest
from datetime import date

from bill_agent.aggregator import GroupKey
from bill_agent.domain import BillType, Source
from bill_agent.scorer import ScoreWeights, select_for_sale


class ScorerTests(unittest.TestCase):
    def test_homogeneous_group_is_deterministic_and_partial_last(self):
        rows = [
            {
                "id": "low",
                "source": "transfer",
                "bill_type": "silver",
                "remaining_face_value_cents": 100_000_000,
                "buy_rate": 0.016,
                "adjusted_maturity_date": "2026-09-15",
                "is_key_sector": 0,
                "status": "holding",
            },
            {
                "id": "high",
                "source": "transfer",
                "bill_type": "silver",
                "remaining_face_value_cents": 100_000_000,
                "buy_rate": 0.016,
                "adjusted_maturity_date": "2026-09-15",
                "is_key_sector": 0,
                "status": "holding",
            },
        ]
        key = GroupKey(
            Source.TRANSFER,
            BillType.SILVER,
            3,
            0.016,
            "2026-09",
            False,
        )
        selected = select_for_sale(
            rows,
            group_key=key,
            target_amount=1_500_000,
            decision_date=date(2026, 6, 30),
            market_rate=0.014,
            weights=ScoreWeights(spread=999, tenor=999, rwa=999),
        )
        self.assertEqual([item.bill_id for item in selected], ["high", "low"])
        self.assertEqual(selected[0].amount, 1_000_000)
        self.assertEqual(selected[1].amount, 500_000)
        self.assertEqual([item.score for item in selected], [0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
