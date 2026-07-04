import unittest
from datetime import date, timedelta

from bill_agent.rate_predictor import ScaledAnalogForecaster


class RatePredictorTests(unittest.TestCase):
    def test_forecast_replays_prior_year_direction(self):
        history = {}
        start = date(2025, 1, 1)
        for offset in range(520):
            day = start + timedelta(days=offset)
            history[day] = 0.01 + offset * 0.00001

        forecast = ScaledAnalogForecaster().forecast(
            {"1M": history},
            date(2026, 6, 1),
            date(2026, 6, 3),
        )["1M"]

        self.assertGreater(
            forecast[date(2026, 6, 2)],
            forecast[date(2026, 6, 1)],
        )
        self.assertGreaterEqual(min(forecast.values()), 0)


if __name__ == "__main__":
    unittest.main()
