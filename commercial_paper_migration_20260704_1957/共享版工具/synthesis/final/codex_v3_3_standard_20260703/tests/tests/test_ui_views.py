import unittest
from datetime import date

import pandas as pd

from bill_agent.ui_views import aggregate_asset_view, prepare_asset_snapshot


class AssetViewTests(unittest.TestCase):
    def test_asset_snapshot_keeps_product_term_and_weighted_metrics(self):
        raw = pd.DataFrame(
            [
                {
                    "source": "direct",
                    "bill_type": "silver",
                    "is_key_sector": 1,
                    "project_code": 12501,
                    "buy_rate": 0.0123,
                    "adjusted_maturity_date": "2025-03-31",
                    "bill_count": 2,
                    "amount": 20_000_000_000.0,
                    "rwa_ratio": 0.4,
                },
                {
                    "source": "transfer",
                    "bill_type": "commercial",
                    "is_key_sector": 0,
                    "project_code": 12602,
                    "buy_rate": 0.0150,
                    "adjusted_maturity_date": "2025-01-31",
                    "bill_count": 1,
                    "amount": 10_000_000_000.0,
                    "rwa_ratio": 0.4,
                },
            ]
        )

        snapshot = prepare_asset_snapshot(raw, date(2024, 12, 31))
        self.assertEqual(snapshot.iloc[0]["产品"], "直贴·银行承兑汇票")
        self.assertEqual(snapshot.iloc[0]["期限"], "3M")
        self.assertEqual(snapshot.iloc[1]["期限"], "1M")

        view = aggregate_asset_view(snapshot, "来源", "期限")
        direct = view[view["观察维度"] == "直贴"].iloc[0]
        self.assertAlmostEqual(direct["平均买入利率（bp）"], 123.0)
        self.assertAlmostEqual(direct["表内RWA（亿元）"], 80.0)


if __name__ == "__main__":
    unittest.main()
