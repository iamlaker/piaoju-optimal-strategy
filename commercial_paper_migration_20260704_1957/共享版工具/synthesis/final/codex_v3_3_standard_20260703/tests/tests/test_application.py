import tempfile
import unittest
from datetime import date
from pathlib import Path

from bill_agent.application import (
    BillAgentService,
    ExecutionConstraintError,
    _allocate_cents,
)
from bill_agent.calendar import BusinessCalendar
from bill_agent.db import BillDatabase
from bill_agent.domain import Bill, BillType, Source
from bill_agent.lp import ConstraintSchedule, LPBuilder, LPSolution
from bill_agent.rates import RateRepository
from bill_agent.simulation import SimulationRunner


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = BillDatabase(Path(self.temp_dir.name) / "app.sqlite")
        self.db.initialize()
        rate_rows = []
        for day in ("2025-01-02", "2025-01-03"):
            rate_rows.append((day, "DR001", "", 0.01, 0, "test"))
            for tenor in ("ON", "1M", "2M", "3M", "4M", "5M", "6M"):
                rate_rows.append(
                    (day, "TRANSFER", tenor, 0.015, 0, "test")
                )
        rate_rows.append(("2025-01-01", "DR001", "", 0.01, 0, "test"))
        for tenor in ("ON", "1M", "2M", "3M", "4M", "5M", "6M"):
            rate_rows.append(("2025-01-01", "TRANSFER", tenor, 0.015, 0, "test"))
        self.db.upsert_rates(rate_rows)
        self.calendar = BusinessCalendar()
        self.service = BillAgentService(
            self.db,
            self.calendar,
            rate_repository=RateRepository(
                self.db,
                forecast_start=date(2027, 1, 1),
            ),
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_problem_factory_locks_nonworkday_trades(self):
        bill = Bill(
            bill_id="existing",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=10_000_000,
            remaining_face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 3, 15),
            adjusted_maturity_date=date(2025, 3, 17),
        )
        self.db.insert_bill(bill)
        start = date(2025, 1, 3)  # Friday; horizon includes Saturday.
        constraints = ConstraintSchedule(
            total_scale={
                date(2025, 1, 3): 100_000_000,
                date(2025, 1, 4): 100_000_000,
            },
            daily_buy_limit={
                date(2025, 1, 3): 0,
                date(2025, 1, 4): 0,
            },
            daily_sell_limit={
                date(2025, 1, 3): 0,
                date(2025, 1, 4): 100_000_000,
            },
        )
        problem = self.service.build_problem(start, 2, constraints)
        self.assertIn(date(2025, 1, 3), problem.trade_dates)
        self.assertNotIn(date(2025, 1, 4), problem.trade_dates)
        solution, execution = self.service.solve_and_execute(
            start,
            2,
            constraints,
        )
        self.assertTrue(solution.success, solution.message)
        saturday_sells = sum(
            amount
            for (day, _), amount in solution.sells.items()
            if day == date(2025, 1, 4)
        )
        self.assertEqual(saturday_sells, 0)
        self.assertIsNotNone(execution)

    def test_record_purchase_is_atomic_and_auditable(self):
        bill = Bill(
            bill_id="active",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=1_000_000,
            remaining_face_value=1_000_000,
            buy_rate=0.015,
            buy_date=date(2025, 1, 2),
            issue_date=None,
            contractual_maturity_date=date(2025, 2, 1),
            adjusted_maturity_date=date(2025, 2, 3),
        )
        trade_id = self.db.record_purchase(bill, market_rate=0.015)
        self.assertGreater(trade_id, 0)
        connection = self.db.connect()
        try:
            counts = (
                connection.execute("SELECT COUNT(*) FROM bills").fetchone()[0],
                connection.execute("SELECT COUNT(*) FROM trades").fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM bill_events"
                ).fetchone()[0],
            )
        finally:
            connection.close()
        self.assertEqual(counts, (1, 1, 1))

    def test_c9_passive_commercial_transfer_can_sell_but_cannot_active_buy(self):
        bill = Bill(
            bill_id="passive-commercial",
            project_code=12602,
            source=Source.TRANSFER,
            bill_type=BillType.COMMERCIAL,
            face_value=10_000_000,
            remaining_face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 3, 15),
            adjusted_maturity_date=date(2025, 3, 17),
        )
        self.db.insert_bill(bill)
        problem = self.service.build_problem(
            date(2025, 1, 2),
            1,
            ConstraintSchedule(
                total_scale={date(2025, 1, 2): 100_000_000},
                daily_buy_limit={date(2025, 1, 2): 0},
                daily_sell_limit={date(2025, 1, 2): 100_000_000},
            ),
        )
        passive_groups = [
            group
            for group in problem.groups
            if group.source is Source.TRANSFER
            and group.bill_type is BillType.COMMERCIAL
        ]
        self.assertEqual(len(passive_groups), 1)
        group = passive_groups[0]
        self.assertTrue(group.sell_allowed)
        self.assertTrue(
            all(
                group.group_id not in family.allocations
                for family in problem.buy_families
            )
        )
        model = LPBuilder().build(problem)
        self.assertIn("C8", model.ub_labels)
        execution = self.service.execute_first_day(
            date(2025, 1, 2),
            LPSolution(
                success=True,
                status=0,
                message="test",
                objective=0,
                buys={},
                sells={(date(2025, 1, 2), group.group_id): 1_000_000},
                holdings={},
                cash={},
            ),
        )
        self.assertEqual(execution.sell_amount, 1_000_000)
        connection = self.db.connect()
        try:
            sold_code = connection.execute(
                """
                SELECT b.project_code
                FROM trades t JOIN bills b ON b.id=t.bill_id
                WHERE t.trade_type='sell'
                """
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(sold_code, 12602)

    def test_prior_sales_feed_initial_off_balance_rwa(self):
        bill = Bill(
            bill_id="sold-before-window",
            project_code=12501,
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            face_value=10_000_000,
            remaining_face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 3, 15),
            adjusted_maturity_date=date(2025, 3, 17),
        )
        self.db.insert_bill(bill)
        self.db.sell_bill(
            bill_id="sold-before-window",
            decision_date=date(2025, 1, 2),
            amount=10_000_000,
            market_rate=0.015,
            realized_pnl=0.0,
        )
        problem = self.service.build_problem(
            date(2025, 1, 3),
            1,
            ConstraintSchedule(
                total_scale={date(2025, 1, 3): 100_000_000},
            ),
        )
        self.assertEqual(
            problem.initial_off_balance_rwa[date(2025, 1, 3)],
            4_000_000,
        )
        boundary = self.service._initial_off_balance_rwa(
            date(2025, 1, 3),
            [date(2025, 3, 16), date(2025, 3, 17)],
        )
        self.assertEqual(boundary[date(2025, 3, 16)], 4_000_000)
        self.assertEqual(boundary[date(2025, 3, 17)], 0)

    def test_cent_allocation_reconciles_exactly(self):
        allocated = _allocate_cents(500_000_000_000, [1 / 31] * 31)
        self.assertEqual(sum(allocated), 500_000_000_000)
        self.assertLessEqual(max(allocated) - min(allocated), 1)

    def test_active_buy_family_uses_actual_settlement_month_and_rate(self):
        decision_date = date(2025, 4, 30)
        service = BillAgentService(
            self.db,
            BusinessCalendar.from_dates(holidays=[date(2025, 6, 2)]),
            rate_repository=self.service.rates,
        )
        curve = {
            (decision_date, "ON"): 0.009,
            (decision_date, "1M"): 0.010,
            (decision_date, "2M"): 0.020,
            (decision_date, "3M"): 0.030,
            (decision_date, "4M"): 0.040,
            (decision_date, "5M"): 0.050,
            (decision_date, "6M"): 0.060,
        }
        groups = {}
        families = service._planning_buy_families(
            [decision_date],
            curve,
            groups,
        )
        one_month = next(
            family for family in families if family.tenor_crossings == 1
        )
        two_month = next(
            family for family in families if family.tenor_crossings == 2
        )
        june_third = next(
            group
            for group in groups.values()
            if group.maturity_date == date(2025, 6, 3)
        )
        self.assertNotIn(june_third.group_id, one_month.allocations)
        self.assertIn(june_third.group_id, two_month.allocations)
        self.assertEqual(june_third.buy_rate, 0.020)
        self.assertAlmostEqual(sum(one_month.allocations.values()), 1.0)
        self.assertAlmostEqual(sum(two_month.allocations.values()), 1.0)

    def test_natural_day_runner_records_nontrade_weekend(self):
        start = date(2025, 1, 3)
        end = date(2025, 1, 4)

        def constraints(day, horizon):
            return ConstraintSchedule(
                total_scale={day: 1_000_000_000},
                daily_buy_limit={day: 0},
                daily_sell_limit={day: 0},
            )

        runner = SimulationRunner(
            self.db,
            self.service,
            constraints,
            horizon_days=1,
        )
        rows = runner.run(start, end)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].solver_message, "NON_TRADE_DAY")
        connection = self.db.connect()
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM simulation_daily"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 2)

    def test_precommit_gate_blocks_constraint_violation(self):
        bill = Bill(
            bill_id="too-large",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=10_000_000,
            remaining_face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 3, 15),
            adjusted_maturity_date=date(2025, 3, 17),
        )
        self.db.insert_bill(bill)
        with self.assertRaises(ExecutionConstraintError):
            self.service.execute_first_day(
                date(2025, 1, 2),
                LPSolution(
                    success=True,
                    status=0,
                    message="test",
                    objective=0,
                    buys={},
                    sells={},
                    holdings={},
                    cash={},
                ),
                constraints=ConstraintSchedule(
                    total_scale={date(2025, 1, 2): 9_000_000},
                ),
            )
        connection = self.db.connect()
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM trades"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)

    def test_runner_records_diagnostics_without_trades_when_infeasible(self):
        bill = Bill(
            bill_id="locked-large",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=10_000_000,
            remaining_face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 3, 15),
            adjusted_maturity_date=date(2025, 3, 17),
        )
        self.db.insert_bill(bill)

        def constraints(day, horizon):
            return ConstraintSchedule(
                total_scale={day: 5_000_000},
                daily_buy_limit={day: 0},
                daily_sell_limit={day: 0},
            )

        rows = SimulationRunner(
            self.db,
            self.service,
            constraints,
            horizon_days=1,
        ).run(date(2025, 1, 2), date(2025, 1, 2))
        self.assertFalse(rows[0].solver_success)
        connection = self.db.connect()
        try:
            diagnostics = connection.execute(
                "SELECT COUNT(*) FROM solver_diagnostics"
            ).fetchone()[0]
            trades = connection.execute(
                "SELECT COUNT(*) FROM trades"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertGreater(diagnostics, 0)
        self.assertEqual(trades, 0)

    def test_baseline_problem_accounts_next_day_but_trades_next_workday(self):
        bill = Bill(
            bill_id="baseline-stock",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=10_000_000,
            remaining_face_value=10_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 3, 15),
            adjusted_maturity_date=date(2025, 3, 17),
        )
        self.db.insert_bill(bill)
        baseline = date(2024, 12, 31)
        dates = [date(2025, 1, 1), date(2025, 1, 2)]
        service = BillAgentService(
            self.db,
            BusinessCalendar.from_dates(holidays=[date(2025, 1, 1)]),
            rate_repository=self.service.rates,
        )
        problem = service.build_problem_from_baseline(
            baseline,
            2,
            ConstraintSchedule(total_scale={day: 100_000_000 for day in dates}),
        )
        self.assertEqual(list(problem.dates), dates)
        self.assertNotIn(date(2025, 1, 1), problem.trade_dates)
        self.assertIn(date(2025, 1, 2), problem.trade_dates)

    def test_baseline_problem_keeps_accounting_start_maturity_cash(self):
        bill = Bill(
            bill_id="matures-on-accounting-start",
            project_code=12601,
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            face_value=7_000_000,
            remaining_face_value=7_000_000,
            buy_rate=0.02,
            buy_date=date(2024, 12, 1),
            issue_date=None,
            contractual_maturity_date=date(2025, 1, 1),
            adjusted_maturity_date=date(2025, 1, 1),
        )
        self.db.insert_bill(bill)
        accounting_start = date(2025, 1, 1)
        service = BillAgentService(
            self.db,
            BusinessCalendar.from_dates(holidays=[accounting_start]),
            rate_repository=self.service.rates,
        )
        problem = service.build_problem_from_baseline(
            date(2024, 12, 31),
            1,
            ConstraintSchedule(
                total_scale={accounting_start: 100_000_000},
                daily_buy_limit={accounting_start: 0},
                daily_sell_limit={accounting_start: 0},
            ),
        )
        self.assertEqual(len(problem.groups), 1)
        self.assertEqual(problem.groups[0].maturity_date, accounting_start)
        self.assertNotIn(accounting_start, problem.trade_dates)
        model = LPBuilder().build(problem)
        cash_row_index = model.eq_labels.index("CASH@2025-01-01")
        self.assertAlmostEqual(
            model.b_eq[cash_row_index] * problem.amount_scale,
            7_000_000,
        )


if __name__ == "__main__":
    unittest.main()
