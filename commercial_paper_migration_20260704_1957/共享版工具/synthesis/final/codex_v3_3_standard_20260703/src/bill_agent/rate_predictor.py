"""可替换的利率预测器与缩放上年波动实现。"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import fmean
from typing import Mapping, Protocol


RateHistory = Mapping[str, Mapping[date, float]]


class RateForecaster(Protocol):
    def forecast(
        self,
        history: RateHistory,
        start: date,
        end: date,
    ) -> dict[str, dict[date, float]]: ...


def _daterange(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("预测结束日不得早于开始日")
    return [
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
    ]


@dataclass(frozen=True, slots=True)
class ScaledAnalogForecaster:
    lookback_days: int = 90

    def forecast(
        self,
        history: RateHistory,
        start: date,
        end: date,
    ) -> dict[str, dict[date, float]]:
        output: dict[str, dict[date, float]] = {}
        for tenor, observations in history.items():
            if not observations:
                raise ValueError(f"{tenor}没有历史利率")
            dates = sorted(observations)
            origin_index = bisect_right(dates, start - timedelta(days=1)) - 1
            if origin_index < 0:
                raise ValueError(f"{tenor}在预测日前没有历史原点")
            origin = float(observations[dates[origin_index]])
            scale = self._scale_factor(observations, dates[origin_index])
            path: dict[date, float] = {}
            previous = origin
            for forecast_date in _daterange(start, end):
                analog_date = self._replace_year_safe(
                    forecast_date,
                    forecast_date.year - 1,
                )
                analog_change = self._historical_change(
                    observations,
                    analog_date,
                )
                previous = max(0.0, previous + analog_change * scale)
                path[forecast_date] = previous
            output[tenor] = path
        return output

    def _scale_factor(
        self,
        observations: Mapping[date, float],
        origin_date: date,
    ) -> float:
        recent_start = origin_date - timedelta(days=self.lookback_days)
        analog_end = self._replace_year_safe(origin_date, origin_date.year - 1)
        analog_start = analog_end - timedelta(days=self.lookback_days)
        recent = self._mean_abs_changes(
            observations,
            recent_start,
            origin_date,
        )
        analog = self._mean_abs_changes(
            observations,
            analog_start,
            analog_end,
        )
        if analog <= 1e-12:
            return 1.0
        return recent / analog

    @staticmethod
    def _mean_abs_changes(
        observations: Mapping[date, float],
        start: date,
        end: date,
    ) -> float:
        values = [
            float(value)
            for day, value in sorted(observations.items())
            if start <= day <= end
        ]
        changes = [
            abs(current - previous)
            for previous, current in zip(values, values[1:])
        ]
        return fmean(changes) if changes else 0.0

    @staticmethod
    def _historical_change(
        observations: Mapping[date, float],
        target: date,
    ) -> float:
        dates = sorted(observations)
        index = bisect_right(dates, target) - 1
        if index <= 0:
            return 0.0
        current_date = dates[index]
        previous_date = dates[index - 1]
        return float(observations[current_date]) - float(
            observations[previous_date]
        )

    @staticmethod
    def _replace_year_safe(value: date, year: int) -> date:
        try:
            return value.replace(year=year)
        except ValueError:
            return value.replace(year=year, day=28)
