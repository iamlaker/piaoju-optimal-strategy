from datetime import date
import unittest

from bill_agent.calendar import BusinessCalendar, month_end_crossings
from bill_agent.china_holidays import DEFAULT_CHINA_CALENDAR
from bill_agent.domain import (
    OFF_BALANCE_RWA,
    ON_BALANCE_RWA,
    BillType,
    Source,
    funding_cost,
    funding_income,
    interest_income,
    market_rate_for_bill_type,
    non_interest_income,
    off_balance_rwa_ratio,
    on_balance_rwa_ratio,
)


class DomainTests(unittest.TestCase):
    def test_month_end_crossings_does_not_decay_inside_month(self):
        maturity = date(2026, 9, 3)
        self.assertEqual(month_end_crossings(date(2026, 6, 1), maturity), 3)
        self.assertEqual(month_end_crossings(date(2026, 6, 30), maturity), 3)
        self.assertEqual(month_end_crossings(date(2026, 7, 1), maturity), 2)

    def test_weekend_and_holiday_maturity_roll_forward_and_accrue(self):
        business_calendar = BusinessCalendar.from_dates([date(2026, 10, 1)])
        self.assertEqual(
            business_calendar.adjusted_maturity(date(2026, 9, 27)),
            date(2026, 9, 28),
        )
        self.assertEqual(
            business_calendar.adjusted_maturity(date(2026, 10, 1)),
            date(2026, 10, 2),
        )
        self.assertAlmostEqual(
            interest_income(100_000_000, 0.018, days=3),
            15_000,
        )
        self.assertEqual(
            DEFAULT_CHINA_CALENDAR.adjusted_maturity(date(2025, 10, 1)),
            date(2025, 10, 9),
        )
        self.assertTrue(
            DEFAULT_CHINA_CALENDAR.is_workday(date(2025, 10, 11))
        )
        self.assertEqual(
            DEFAULT_CHINA_CALENDAR.adjusted_maturity(date(2026, 1, 3)),
            date(2026, 1, 4),
        )

    def test_non_interest_income_sign_is_positive_when_rates_fall(self):
        pnl = non_interest_income(
            face_value=100_000_000,
            buy_rate=0.02,
            market_rate=0.015,
            remaining_days=90,
        )
        self.assertAlmostEqual(pnl, 125_000)

    def test_positive_cash_income_is_cancelled_by_its_funding_cost(self):
        cash_income = funding_income(5_000_000_000, 0.015)
        cost = funding_cost(0, 5_000_000_000, 0.015)
        self.assertAlmostEqual(cash_income - cost, 0)

    def test_all_eight_rwa_weights(self):
        self.assertEqual(ON_BALANCE_RWA[(Source.DIRECT, BillType.SILVER)], 0.40)
        self.assertEqual(
            ON_BALANCE_RWA[(Source.DIRECT, BillType.COMMERCIAL)],
            1.00,
        )
        self.assertEqual(
            ON_BALANCE_RWA[(Source.TRANSFER, BillType.SILVER)],
            0.40,
        )
        self.assertEqual(
            ON_BALANCE_RWA[(Source.TRANSFER, BillType.COMMERCIAL)],
            0.40,
        )
        self.assertEqual(OFF_BALANCE_RWA[(Source.DIRECT, BillType.SILVER)], 0.40)
        self.assertEqual(
            OFF_BALANCE_RWA[(Source.DIRECT, BillType.COMMERCIAL)],
            1.00,
        )
        self.assertEqual(
            OFF_BALANCE_RWA[(Source.TRANSFER, BillType.SILVER)],
            0.08,
        )
        self.assertEqual(
            OFF_BALANCE_RWA[(Source.TRANSFER, BillType.COMMERCIAL)],
            0.40,
        )

    def test_bill_weight_rwa_and_commercial_market_spread(self):
        self.assertEqual(on_balance_rwa_ratio(0.75), 0.75)
        self.assertAlmostEqual(
            off_balance_rwa_ratio(Source.TRANSFER, BillType.SILVER, 0.40),
            0.08,
        )
        self.assertAlmostEqual(
            off_balance_rwa_ratio(Source.TRANSFER, BillType.COMMERCIAL, 0.40),
            0.40,
        )
        self.assertAlmostEqual(
            market_rate_for_bill_type(0.015, BillType.COMMERCIAL),
            0.017,
        )


if __name__ == "__main__":
    unittest.main()
