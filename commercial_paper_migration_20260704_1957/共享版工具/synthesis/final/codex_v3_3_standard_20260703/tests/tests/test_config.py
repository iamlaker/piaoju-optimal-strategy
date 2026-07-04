import tempfile
import unittest
from datetime import date
from pathlib import Path

from bill_agent.config import (
    RuntimeConfig,
    build_constraint_schedule,
    load_runtime_config,
    save_runtime_config,
)
from bill_agent.db import BillDatabase
from bill_agent.domain import ObjectiveMode


class RuntimeConfigTests(unittest.TestCase):
    def test_persistence_and_checkpoint_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            database = BillDatabase(Path(directory) / "config.sqlite")
            expected = RuntimeConfig(
                start_date=date(2025, 3, 28),
                horizon_days=5,
                evaluation_end=date(2025, 4, 1),
                total_scale=100.0,
                month_end_balance=80.0,
                month_end_balance_schedule={},
                monthly_non_interest_minimum_schedule={
                    date(2025, 3, 31): 6.0,
                },
                on_balance_rwa_limit=40.0,
                off_balance_rwa_limit=8.0,
                objective_mode=ObjectiveMode.NON_INTEREST,
                daily_buy_limit=10.0,
                daily_sell_limit=9.0,
                key_sector_minimum=15.0,
                spread_weight=2.0,
                remaining_term_weight=3.0,
                rwa_penalty_weight=4.0,
            )
            save_runtime_config(database, expected)
            actual = load_runtime_config(database)
            self.assertEqual(actual, expected)
            self.assertEqual(actual.score_weights.spread, 2.0)
            self.assertEqual(actual.score_weights.tenor, 3.0)
            self.assertEqual(actual.score_weights.rwa, 4.0)
            self.assertEqual(actual.start_date, date(2025, 3, 28))
            self.assertEqual(actual.evaluation_end, date(2025, 4, 1))

            schedule = build_constraint_schedule(
                actual,
                date(2025, 3, 28),
                5,
            )
            dates = {
                date(2025, 3, 28),
                date(2025, 3, 29),
                date(2025, 3, 30),
                date(2025, 3, 31),
                date(2025, 4, 1),
            }
            self.assertEqual(set(schedule.total_scale), dates)
            self.assertEqual(
                schedule.month_end_balance,
                {date(2025, 3, 31): 80.0},
            )
            self.assertEqual(
                schedule.on_balance_rwa_limit,
                {date(2025, 3, 31): 40.0},
            )
            self.assertEqual(
                schedule.off_balance_rwa_limit,
                {date(2025, 3, 31): 8.0},
            )
            self.assertEqual(
                schedule.key_sector_minimum,
                {date(2025, 3, 31): 15.0},
            )
            self.assertEqual(
                schedule.monthly_non_interest_minimum,
                {date(2025, 3, 31): 6.0},
            )

    def test_none_disables_checkpoint_constraints(self):
        schedule = build_constraint_schedule(
            RuntimeConfig(month_end_balance_schedule={}),
            date(2025, 1, 31),
            1,
        )
        self.assertEqual(schedule.month_end_balance, {})
        self.assertEqual(schedule.on_balance_rwa_limit, {})

    def test_default_month_end_targets_are_enabled(self):
        schedule = build_constraint_schedule(
            RuntimeConfig(),
            date(2025, 1, 2),
            evaluation_end=date(2025, 6, 30),
        )
        self.assertEqual(
            schedule.month_end_balance[date(2025, 2, 28)],
            35_830_000_000.0,
        )
        self.assertEqual(RuntimeConfig().daily_sell_limit, 2_000_000_000.0)

    def test_month_end_schedule_is_per_date(self):
        config = RuntimeConfig(
            start_date=date(2025, 1, 1),
            evaluation_end=date(2025, 3, 31),
            month_end_balance_schedule={
                date(2025, 1, 31): 10.0,
                date(2025, 3, 31): 30.0,
            },
        )
        schedule = build_constraint_schedule(
            config,
            date(2025, 1, 1),
            evaluation_end=date(2025, 3, 31),
        )
        self.assertEqual(
            schedule.month_end_balance,
            {
                date(2025, 1, 31): 10.0,
                date(2025, 3, 31): 30.0,
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            database = BillDatabase(Path(directory) / "config.sqlite")
            save_runtime_config(database, config)
            self.assertEqual(
                load_runtime_config(database).month_end_balance_schedule,
                config.month_end_balance_schedule,
            )


if __name__ == "__main__":
    unittest.main()
