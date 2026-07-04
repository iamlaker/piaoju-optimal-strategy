import tempfile
import unittest
from datetime import date
from pathlib import Path

from bill_agent.calendar import BusinessCalendar
from bill_agent.db import BillDatabase
from bill_agent.domain import Bill, BillType, Source
from bill_agent.passive_forecast import ensure_direct_forecasts


class PassiveForecastTests(unittest.TestCase):
    def test_prior_year_structure_uses_previous_month_yoy_factor(self):
        with tempfile.TemporaryDirectory() as directory:
            database = BillDatabase(Path(directory) / "forecast.sqlite")
            database.initialize()
            for bill_id, buy_date, amount in (
                ("may25", date(2025, 5, 10), 100),
                ("may26", date(2026, 5, 10), 200),
                ("jun25", date(2025, 6, 10), 300),
            ):
                database.insert_bill(
                    Bill(
                        bill_id=bill_id,
                        project_code=12501,
                        source=Source.DIRECT,
                        bill_type=BillType.SILVER,
                        face_value=amount,
                        remaining_face_value=amount,
                        buy_rate=0.015,
                        buy_date=buy_date,
                        issue_date=None,
                        contractual_maturity_date=date(
                            buy_date.year,
                            min(12, buy_date.month + 1),
                            20,
                        ),
                        adjusted_maturity_date=date(
                            buy_date.year,
                            min(12, buy_date.month + 1),
                            20,
                        ),
                    )
                )
            inserted = ensure_direct_forecasts(
                database,
                BusinessCalendar(),
                date(2026, 6, 30),
            )
            self.assertEqual(inserted, 1)
            connection = database.connect()
            try:
                row = connection.execute(
                    """
                    SELECT buy_date, face_value_cents/100.0 AS amount,
                           data_quality_flag
                    FROM bills
                    WHERE source_file='FORECAST_DIRECT:2026-06'
                    """
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(row["buy_date"], "2026-06-10")
            self.assertEqual(row["amount"], 600)
            self.assertIn("factor=2.", row["data_quality_flag"])


if __name__ == "__main__":
    unittest.main()
