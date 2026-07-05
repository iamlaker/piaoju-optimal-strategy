import sqlite3
import tempfile
from datetime import date
from pathlib import Path
import unittest

from bill_agent.db import BillDatabase, money_to_cents
from bill_agent.scenario_data import (
    ScenarioGenerationConfig,
    generate_scenario_simulation,
)


class ScenarioDataTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = BillDatabase(Path(self.temp_dir.name) / "scenario.sqlite")
        self.db.initialize()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_initialize_creates_scenario_tables(self):
        connection = self.db.connect()
        try:
            rate_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(scenario_rate_paths)"
                )
            }
            trade_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(actual_strategy_trades)"
                )
            }
        finally:
            connection.close()

        self.assertIn("path_kind", rate_columns)
        self.assertIn("rate_type", rate_columns)
        self.assertIn("trade_type", trade_columns)
        self.assertIn("bill_weight", trade_columns)

    def test_generate_writes_actual_and_forecast_rate_paths(self):
        self._seed_rates()
        summary = generate_scenario_simulation(self.db, self._short_config())

        connection = self.db.connect()
        try:
            rows = connection.execute(
                """
                SELECT path_kind, rate_type, tenor, rate_value
                FROM scenario_rate_paths
                WHERE scenario_id='scenario-test'
                ORDER BY path_kind, rate_date, rate_type, tenor
                """
            ).fetchall()
        finally:
            connection.close()

        self.assertGreater(summary.actual_rate_path_rows, 0)
        self.assertGreater(summary.forecast_rate_path_rows, 0)
        self.assertEqual({"actual", "forecast"}, {row["path_kind"] for row in rows})
        actual_1m = [
            float(row["rate_value"])
            for row in rows
            if row["path_kind"] == "actual"
            and row["rate_type"] == "TRANSFER"
            and row["tenor"] == "1M"
        ]
        forecast_1m = [
            float(row["rate_value"])
            for row in rows
            if row["path_kind"] == "forecast"
            and row["rate_type"] == "TRANSFER"
            and row["tenor"] == "1M"
        ]
        self.assertEqual(len(actual_1m), len(forecast_1m))
        self.assertLess(
            max(abs(a - f) for a, f in zip(actual_1m, forecast_1m)),
            0.0020,
        )

    def test_generate_actual_strategy_trades_starts_on_trade_start(self):
        self._seed_rates()
        self._seed_passive_bills()
        summary = generate_scenario_simulation(self.db, self._short_config())

        connection = self.db.connect()
        try:
            first_trade = connection.execute(
                """
                SELECT MIN(trade_date)
                FROM actual_strategy_trades
                WHERE strategy_id='actual_strategy_scenario-test'
                """
            ).fetchone()[0]
            totals = connection.execute(
                """
                SELECT COUNT(*) AS cnt,
                       SUM(face_value_cents) AS face_value_cents,
                       MIN(buy_rate) AS min_buy_rate,
                       MAX(buy_rate) AS max_buy_rate
                FROM actual_strategy_trades
                WHERE strategy_id='actual_strategy_scenario-test'
                """
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(first_trade, "2025-01-02")
        self.assertGreater(summary.actual_strategy_trade_rows, 0)
        self.assertEqual(totals["cnt"], summary.actual_strategy_trade_rows)
        self.assertLess(totals["face_value_cents"], money_to_cents(25_000_000))
        self.assertGreaterEqual(totals["min_buy_rate"], 0.0)
        self.assertLess(totals["max_buy_rate"], 0.05)

    def test_forecast_allows_negative_direct_spread(self):
        self._seed_rates()
        self._seed_negative_spread_direct_bills()
        summary = generate_scenario_simulation(self.db, self._short_config())

        self.assertLess(summary.direct_spread_key_sector, 0.0)
        self.assertLess(summary.direct_spread_non_key_sector, 0.0)

    def _short_config(self) -> ScenarioGenerationConfig:
        return ScenarioGenerationConfig(
            scenario_id="scenario-test",
            as_of_date=date(2024, 12, 31),
            start_date=date(2025, 1, 1),
            end_date=date(2025, 1, 5),
            trade_start_date=date(2025, 1, 2),
            seed=7,
        )

    def _seed_rates(self) -> None:
        rows = []
        for day in range(1, 6):
            rate_date = f"2025-01-0{day}"
            rows.extend(
                [
                    (rate_date, "TRANSFER", "1M", 0.0180 + day * 0.00001, 0, "test"),
                    (rate_date, "TRANSFER", "3M", 0.0185 + day * 0.00001, 0, "test"),
                    (rate_date, "DR001", "", 0.0150 + day * 0.00001, 0, "test"),
                    (rate_date, "NCD", "1M", 0.0170 + day * 0.00001, 0, "test"),
                ]
            )
        self.db.upsert_rates(rows)

    def _seed_passive_bills(self) -> None:
        with self.db.transaction() as connection:
            for index in range(4):
                connection.execute(
                    """
                    INSERT INTO bills (
                        id, project_code, source, bill_type,
                        face_value_cents, remaining_face_value_cents,
                        buy_rate, buy_date, issue_date,
                        contractual_maturity_date, adjusted_maturity_date,
                        is_key_sector, bill_weight, source_file, source_sheet, source_row
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        f"passive-{index}",
                        12501 if index % 2 == 0 else 12602,
                        "direct" if index % 2 == 0 else "transfer",
                        "silver" if index % 2 == 0 else "commercial",
                        money_to_cents(1_000_000 + index * 100_000),
                        money_to_cents(1_000_000 + index * 100_000),
                        0.018 + index * 0.0002,
                        f"2025-01-0{index + 1}",
                        "2024-10-01",
                        "2025-03-01",
                        "2025-03-03",
                        index % 2,
                        0.40 if index != 3 else 1.00,
                        "seed",
                        "sheet",
                        index + 1,
                    ),
                )

    def _seed_negative_spread_direct_bills(self) -> None:
        with self.db.transaction() as connection:
            for index, is_key in enumerate([0, 1]):
                connection.execute(
                    """
                    INSERT INTO bills (
                        id, project_code, source, bill_type,
                        face_value_cents, remaining_face_value_cents,
                        buy_rate, buy_date, issue_date,
                        contractual_maturity_date, adjusted_maturity_date,
                        is_key_sector, bill_weight, source_file, source_sheet, source_row
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        f"negative-spread-{index}",
                        12501,
                        "direct",
                        "silver",
                        money_to_cents(1_000_000),
                        money_to_cents(1_000_000),
                        0.0170,
                        "2025-01-03",
                        "2024-10-01",
                        "2025-03-01",
                        "2025-03-03",
                        is_key,
                        0.40,
                        "spread",
                        "sheet",
                        index + 1,
                    ),
                )


if __name__ == "__main__":
    unittest.main()
