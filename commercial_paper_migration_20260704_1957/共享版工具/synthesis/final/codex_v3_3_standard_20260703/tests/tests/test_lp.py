import unittest
from datetime import date, timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
import types

from bill_agent.domain import BillType, ObjectiveMode, Source
from bill_agent.calendar import BusinessCalendar
from bill_agent.cohorts import build_uniform_buy_cohorts
from bill_agent.lp import (
    ConstraintSchedule,
    LPBuyFamily,
    LPBuilder,
    LPGroup,
    LPInput,
    LPSolver,
)


class LPTests(unittest.TestCase):
    def test_mindopt_solution_parser_reads_column_values(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "model.sol"
            path.write_text(
                "\n".join(
                    [
                        "PRIMAL OBJECTIVE : -1.25000000000000E+02",
                        "PROBLEM STATUS   : OPTIMAL",
                        "",
                        "VARIABLES",
                        "c0 +1.00000000000000E+00",
                        "c2 +3.50000000000000E+00",
                        "CONSTRAINTS",
                        "r0 +0.00000000000000E+00",
                    ]
                ),
                encoding="utf-8",
            )
            values, objective, status = LPSolver._read_mindopt_solution(path, 4)
        self.assertEqual(status, "OPTIMAL")
        self.assertEqual(objective, -125.0)
        self.assertEqual(values.tolist(), [1.0, 0.0, 3.5, 0.0])

    def test_mindopt_cli_defaults_to_primal_dual_solution_target(self):
        current = date(2026, 6, 1)
        model = LPBuilder().build(
            LPInput(
                dates=[current],
                groups=[],
                dr001={current: 0.0},
                market_rates={},
                constraints=ConstraintSchedule(total_scale={current: 0}),
            )
        )
        command_seen = []

        def fake_write(_model, path, _highspy):
            path.write_text("NAME fake\n", encoding="utf-8")
            return "ok"

        def fake_run(command, **_kwargs):
            command_seen.extend(command)
            Path(command[1]).with_suffix(".sol").write_text(
                "\n".join(["PROBLEM STATUS   : OPTIMAL", "VARIABLES", "CONSTRAINTS"]),
                encoding="utf-8",
            )
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with TemporaryDirectory() as folder:
            executable = Path(folder) / "mindopt.exe"
            executable.write_text("", encoding="utf-8")
            with patch.dict("sys.modules", {"highspy": types.SimpleNamespace()}):
                with patch.object(LPSolver, "_write_highs_mps", side_effect=fake_write):
                    with patch("bill_agent.lp.subprocess.run", side_effect=fake_run):
                        result = LPSolver(
                            method="mindopt",
                            options={"mindopt_executable": str(executable)},
                        )._solve_mindopt(model)

        self.assertTrue(result.success, result.message)
        self.assertIn("SolutionTarget=1", command_seen)

    def test_q005_objective_is_algebraically_equal_to_explicit_cost(self):
        current = date(2026, 6, 1)
        scale = 100_000_000.0
        buy_rate = 0.02
        dr001 = 0.015
        group = LPGroup(
            group_id="q005",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 9, 15),
            buy_rate=buy_rate,
            initial_holding=100_000_000,
            sell_allowed=False,
        )
        next_day = current + timedelta(days=1)
        model = LPBuilder().build(
            LPInput(
                dates=[current, next_day],
                groups=[group],
                dr001={current: dr001, next_day: dr001},
                market_rates={
                    (current, "3M"): 0.015,
                    (next_day, "3M"): 0.015,
                },
                constraints=ConstraintSchedule(
                    total_scale={
                        current: 200_000_000,
                        next_day: 200_000_000,
                    },
                ),
                amount_scale=scale,
            )
        )
        explicit_interest_less_holding_cost = -(
            buy_rate * scale / 360.0
            - dr001 * scale / 360.0
        )
        self.assertAlmostEqual(
            model.c[model.index.holding(0, 0)],
            explicit_interest_less_holding_cost,
        )
        # 正现金资金收益与正现金负债成本均用当日DR001，净系数严格为0。
        self.assertEqual(model.c[model.index.cash(0)], 0.0)

    def test_uniform_buy_cohorts_use_actual_settlement_month(self):
        current = date(2026, 6, 15)
        groups = build_uniform_buy_cohorts(
            buy_date=current,
            crossings=1,
            market_rate=0.015,
            business_calendar=BusinessCalendar(),
        )
        self.assertEqual(len(groups), 31)
        self.assertEqual(groups[0].contractual_maturity_date, date(2026, 7, 1))
        self.assertEqual(groups[-1].contractual_maturity_date, date(2026, 7, 31))
        self.assertAlmostEqual(sum(group.buy_fraction for group in groups), 1)
        self.assertTrue(all(group.maturity_date.month == 7 for group in groups))
        inventory_groups = [
            LPGroup(
                group_id=f"g{index}",
                source=Source.TRANSFER,
                bill_type=BillType.SILVER,
                maturity_date=cohort.maturity_date,
                buy_rate=0.015,
            )
            for index, cohort in enumerate(groups)
        ]
        family = LPBuyFamily(
            family_id="family",
            buy_date=current,
            tenor_crossings=1,
            market_rate=0.015,
            allocations={
                group.group_id: cohort.buy_fraction
                for group, cohort in zip(inventory_groups, groups)
            },
        )
        data = LPInput(
            dates=[current],
            groups=inventory_groups,
            buy_families=[family],
            dr001={current: 0.01},
            market_rates={(current, "1M"): 0.015},
            constraints=ConstraintSchedule(
                total_scale={current: 31_000_000},
                month_end_balance={current: 31_000_000},
                daily_buy_limit={current: 31_000_000},
            ),
        )
        solution = LPSolver().solve(LPBuilder().build(data))
        self.assertTrue(solution.success, solution.message)
        family_total = sum(solution.buys.values())
        for group, cohort in zip(inventory_groups, groups):
            self.assertAlmostEqual(
                solution.holdings[(current, group.group_id)] / family_total,
                cohort.buy_fraction,
                places=6,
            )

    def test_month_end_roll_is_reassigned_to_next_tenor_family(self):
        calendar = BusinessCalendar.from_dates(
            holidays=[date(2025, 6, 2)],
        )
        one_month = build_uniform_buy_cohorts(
            buy_date=date(2025, 4, 30),
            crossings=1,
            market_rate=0.015,
            business_calendar=calendar,
        )
        two_month = build_uniform_buy_cohorts(
            buy_date=date(2025, 4, 30),
            crossings=2,
            market_rate=0.015,
            business_calendar=calendar,
        )
        self.assertEqual(len(one_month), 30)
        self.assertEqual(
            one_month[-1].contractual_maturity_date,
            date(2025, 5, 30),
        )
        shifted = [
            cohort
            for cohort in two_month
            if cohort.contractual_maturity_date == date(2025, 5, 31)
        ]
        self.assertEqual(len(shifted), 1)
        self.assertEqual(shifted[0].maturity_date, date(2025, 6, 3))
        self.assertTrue(
            all(cohort.maturity_date.month == 6 for cohort in two_month)
        )

    def test_builder_skips_post_maturity_objective_terms(self):
        dates = [date(2026, 6, 29) + timedelta(days=i) for i in range(4)]
        group = LPGroup(
            group_id="mature-inside-horizon",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.02,
            initial_holding=100_000_000,
        )
        model = LPBuilder().build(
            LPInput(
                dates=dates,
                groups=[group],
                dr001={day: 0.015 for day in dates},
                market_rates={
                    (dates[0], "1M"): 0.015,
                    (dates[1], "1M"): 0.015,
                },
                constraints=ConstraintSchedule(
                    total_scale={day: 200_000_000 for day in dates},
                ),
            )
        )
        self.assertNotIn((2, 0), model.index.holding_map)
        self.assertNotIn((2, 0), model.index.sell_map)

    def test_solver_respects_daily_sell_and_holding(self):
        dates = [date(2026, 6, 1) + timedelta(days=i) for i in range(2)]
        group = LPGroup(
            group_id="g1",
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 9, 15),
            buy_rate=0.02,
            initial_holding=100_000_000,
            on_balance_rwa_weight=0.40,
            off_balance_rwa_weight=0.08,
        )
        data = LPInput(
            dates=dates,
            groups=[group],
            dr001={day: 0.015 for day in dates},
            market_rates={
                (day, "3M"): 0.01
                for day in dates
            },
            constraints=ConstraintSchedule(
                total_scale={day: 200_000_000 for day in dates},
                daily_sell_limit={day: 10_000_000 for day in dates},
            ),
        )
        solution = LPSolver().solve(LPBuilder().build(data))
        self.assertTrue(solution.success, solution.message)
        for day in dates:
            self.assertLessEqual(solution.sells[(day, "g1")], 10_000_000.01)
        self.assertLessEqual(
            sum(solution.sells.values()),
            20_000_000.01,
        )

    def test_infeasible_month_end_returns_no_decisions(self):
        current = date(2026, 6, 30)
        group = LPGroup(
            group_id="g1",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 9, 15),
            buy_rate=0.02,
            initial_holding=100_000_000,
            on_balance_rwa_weight=0.40,
            off_balance_rwa_weight=0.40,
        )
        data = LPInput(
            dates=[current],
            groups=[group],
            dr001={current: 0.015},
            market_rates={(current, "3M"): 0.015},
            constraints=ConstraintSchedule(
                total_scale={current: 50_000_000},
                month_end_balance={current: 100_000_000},
                daily_sell_limit={current: 0},
            ),
        )
        solution = LPSolver().solve(LPBuilder().build(data))
        self.assertFalse(solution.success)
        self.assertEqual(solution.buys, {})
        self.assertIsNone(solution.objective)
        self.assertTrue(
            any(key.startswith(("C1@", "C2@")) for key in solution.relaxations)
        )

    def test_active_buy_can_be_sold_on_same_day(self):
        current = date(2026, 6, 1)
        group = LPGroup(
            group_id="active-cohort",
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.02,
        )
        family = LPBuyFamily(
            family_id="buy-1m",
            buy_date=current,
            tenor_crossings=1,
            market_rate=0.01,
            allocations={group.group_id: 1.0},
        )
        solution = LPSolver().solve(
            LPBuilder().build(
                LPInput(
                    dates=[current],
                    groups=[group],
                    buy_families=[family],
                    dr001={current: 0.01},
                    market_rates={(current, "1M"): 0.01},
                    constraints=ConstraintSchedule(
                        total_scale={current: 100_000_000},
                        month_end_balance={current: 0},
                        daily_buy_limit={current: 10_000_000},
                        daily_sell_limit={current: 10_000_000},
                    ),
                )
            )
        )
        self.assertTrue(solution.success)
        self.assertAlmostEqual(
            solution.buys[(current, family.family_id)],
            10_000_000,
            places=2,
        )
        self.assertAlmostEqual(
            solution.sells[(current, group.group_id)],
            10_000_000,
            places=2,
        )

    def test_daily_sell_limit_counts_initial_and_same_day_inflows(self):
        current = date(2026, 6, 1)
        old = LPGroup(
            group_id="old",
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.03,
            initial_holding=10_000_000,
        )
        direct_today = LPGroup(
            group_id="direct_today",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.03,
        )
        transfer_today = LPGroup(
            group_id="transfer_today",
            source=Source.TRANSFER,
            bill_type=BillType.COMMERCIAL,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.03,
        )
        solution = LPSolver().solve(
            LPBuilder().build(
                LPInput(
                    dates=[current],
                    groups=[old, direct_today, transfer_today],
                    passive_inflows={
                        (current, direct_today.group_id): 10_000_000,
                        (current, transfer_today.group_id): 10_000_000,
                    },
                    dr001={current: 0.01},
                    market_rates={(current, "1M"): 0.0},
                    constraints=ConstraintSchedule(
                        total_scale={current: 100_000_000},
                        month_end_balance={current: 20_000_000},
                        daily_sell_limit={current: 10_000_000},
                    ),
                )
            )
        )
        self.assertTrue(solution.success, solution.message)
        self.assertAlmostEqual(
            sum(
                amount
                for (day, _), amount in solution.sells.items()
                if day == current
            ),
            10_000_000,
            places=2,
        )
        self.assertAlmostEqual(
            sum(
                amount
                for (day, _), amount in solution.holdings.items()
                if day == current
            ),
            20_000_000,
            places=2,
        )

    def test_commercial_market_rate_adds_twenty_bp_in_lp_objective(self):
        current = date(2026, 6, 1)
        group = LPGroup(
            group_id="commercial",
            source=Source.DIRECT,
            bill_type=BillType.COMMERCIAL,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.03,
            initial_holding=10_000_000,
        )
        model = LPBuilder().build(
            LPInput(
                dates=[current],
                groups=[group],
                dr001={current: 0.0},
                market_rates={(current, "1M"): 0.01},
                constraints=ConstraintSchedule(
                    total_scale={current: 100_000_000},
                    daily_sell_limit={current: 10_000_000},
                ),
                objective_mode=ObjectiveMode.NON_INTEREST,
            )
        )
        # Sale gain uses 0.01+20bp=0.012, not the raw silver rate.
        expected_sale_pnl = (0.03 - 0.012) * 30 / 360 * 100_000_000
        self.assertAlmostEqual(
            -model.objective_constant,
            expected_sale_pnl * (10_000_000 / 100_000_000),
            delta=1e-2,
        )

    def test_objective_modes_exclude_terminal_fair_value_when_requested(self):
        current = date(2026, 6, 1)
        group = LPGroup(
            group_id="hold",
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 1),
            buy_rate=0.03,
            initial_holding=10_000_000,
            sell_allowed=False,
        )
        common = dict(
            dates=[current],
            groups=[group],
            dr001={current: 0.0},
            market_rates={(current, "1M"): 0.01},
            constraints=ConstraintSchedule(total_scale={current: 100_000_000}),
        )
        comprehensive = LPBuilder().build(
            LPInput(**common, objective_mode=ObjectiveMode.COMPREHENSIVE_RETURN)
        )
        interest_non_interest = LPBuilder().build(
            LPInput(**common, objective_mode=ObjectiveMode.INTEREST_NON_INTEREST)
        )
        self.assertLess(
            comprehensive.c[comprehensive.index.holding(0, 0)],
            interest_non_interest.c[interest_non_interest.index.holding(0, 0)],
        )

    def test_monthly_non_interest_minimum_generates_constraint(self):
        current = date(2026, 6, 30)
        group = LPGroup(
            group_id="sellable",
            source=Source.TRANSFER,
            bill_type=BillType.SILVER,
            maturity_date=date(2026, 7, 30),
            buy_rate=0.03,
            initial_holding=10_000_000,
        )
        model = LPBuilder().build(
            LPInput(
                dates=[current],
                groups=[group],
                dr001={current: 0.0},
                market_rates={(current, "1M"): 0.01},
                constraints=ConstraintSchedule(
                    total_scale={current: 100_000_000},
                    daily_sell_limit={current: 10_000_000},
                    monthly_non_interest_minimum={current: 10_000},
                ),
            )
        )
        self.assertIn("C10_NON_INTEREST_MIN@2026-06-30", model.ub_labels)

    def test_maturity_cash_does_not_count_against_sell_limit(self):
        current = date(2026, 6, 30)
        group = LPGroup(
            group_id="matures-today",
            source=Source.DIRECT,
            bill_type=BillType.SILVER,
            maturity_date=current,
            buy_rate=0.03,
            initial_holding=10_000_000,
        )
        solution = LPSolver().solve(
            LPBuilder().build(
                LPInput(
                    dates=[current],
                    groups=[group],
                    dr001={current: 0.0},
                    market_rates={(current, "ON"): 0.01},
                    constraints=ConstraintSchedule(
                        total_scale={current: 100_000_000},
                        daily_sell_limit={current: 0},
                    ),
                )
            )
        )
        self.assertTrue(solution.success, solution.message)
        self.assertEqual(sum(solution.sells.values()), 0)


if __name__ == "__main__":
    unittest.main()
