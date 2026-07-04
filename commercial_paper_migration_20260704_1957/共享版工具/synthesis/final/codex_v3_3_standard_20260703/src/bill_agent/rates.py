"""SQLite行情读取、自然日补齐与2026-06起预测。"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from typing import Iterable

from .aggregator import rate_bucket_low
from .db import BillDatabase
from .domain import BillType, market_rate_for_bill_type
from .rate_predictor import ScaledAnalogForecaster


def _days(start: date, end: date) -> list[date]:
    return [
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
    ]


class RateRepository:
    def __init__(
        self,
        database: BillDatabase,
        forecaster: ScaledAnalogForecaster | None = None,
        forecast_start: date = date(2026, 6, 1),
    ):
        self.database = database
        self.forecaster = forecaster or ScaledAnalogForecaster()
        self.forecast_start = forecast_start

    def daily_transfer_curve(
        self,
        start: date,
        end: date,
    ) -> dict[tuple[date, str], float]:
        history = self._load_history("TRANSFER")
        tenors = sorted(history)
        actual_end = min(end, self.forecast_start - timedelta(days=1))
        output: dict[tuple[date, str], float] = {}
        if start <= actual_end:
            for tenor in tenors:
                filled = self._fill_daily(history[tenor], start, actual_end)
                output.update(
                    {(day, tenor): value for day, value in filled.items()}
                )
        if end >= self.forecast_start:
            forecast_from = max(start, self.forecast_start)
            forecast = self.forecaster.forecast(
                history,
                forecast_from,
                end,
            )
            for tenor, path in forecast.items():
                output.update(
                    {
                        (day, tenor): rate_bucket_low(value)
                        for day, value in path.items()
                    }
                )
        return output

    def daily_dr001(self, start: date, end: date) -> dict[date, float]:
        history = self._load_history("DR001").get("", {})
        actual_end = min(end, self.forecast_start - timedelta(days=1))
        output: dict[date, float] = {}
        if start <= actual_end:
            output.update(self._fill_daily(history, start, actual_end))
        if end >= self.forecast_start:
            forecast_from = max(start, self.forecast_start)
            output.update(
                self.forecaster.forecast(
                    {"": history},
                    forecast_from,
                    end,
                )[""]
            )
        return output

    @staticmethod
    def market_rate(
        curve: dict[tuple[date, str], float],
        current: date,
        tenor: str,
        bill_type: BillType,
    ) -> float:
        return market_rate_for_bill_type(curve[(current, tenor)], bill_type)

    def _load_history(
        self,
        rate_type: str,
    ) -> dict[str, dict[date, float]]:
        connection = self.database.connect()
        try:
            rows = connection.execute(
                """
                SELECT rate_date, tenor, rate_value
                FROM rates WHERE rate_type=?
                ORDER BY rate_date
                """,
                (rate_type,),
            ).fetchall()
        finally:
            connection.close()
        history: dict[str, dict[date, float]] = {}
        for row in rows:
            history.setdefault(str(row["tenor"]), {})[
                date.fromisoformat(row["rate_date"])
            ] = (
                rate_bucket_low(float(row["rate_value"]))
                if rate_type == "TRANSFER"
                else float(row["rate_value"])
            )
        if not history:
            raise ValueError(f"数据库缺少{rate_type}行情")
        return history

    @staticmethod
    def _fill_daily(
        observations: dict[date, float],
        start: date,
        end: date,
    ) -> dict[date, float]:
        dates = sorted(observations)
        if not dates:
            raise ValueError("行情序列为空")
        result: dict[date, float] = {}
        for current in _days(start, end):
            index = bisect_right(dates, current) - 1
            if index < 0:
                index = bisect_left(dates, current)
            result[current] = float(observations[dates[index]])
        return result
