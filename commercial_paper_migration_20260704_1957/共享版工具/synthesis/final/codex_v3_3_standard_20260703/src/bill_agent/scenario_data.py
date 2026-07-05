"""Scenario data snapshots for ex-ante versus actual comparison."""

from __future__ import annotations

import csv
import hashlib
import math
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .db import BillDatabase, money_to_cents


@dataclass(frozen=True, slots=True)
class ScenarioGenerationConfig:
    scenario_id: str = "baseline_20241231_actual_vs_forecast"
    as_of_date: date = date(2024, 12, 31)
    start_date: date = date(2025, 1, 1)
    end_date: date = date(2026, 5, 31)
    trade_start_date: date = date(2025, 1, 2)
    seed: int = 20241231


@dataclass(frozen=True, slots=True)
class ScenarioGenerationSummary:
    scenario_id: str
    as_of_date: date
    start_date: date
    end_date: date
    actual_rate_path_rows: int
    forecast_rate_path_rows: int
    actual_strategy_trade_rows: int
    actual_strategy_face_value: float
    direct_spread_key_sector: float
    direct_spread_non_key_sector: float


def generate_scenario_simulation(
    database: BillDatabase,
    config: ScenarioGenerationConfig,
) -> ScenarioGenerationSummary:
    if config.trade_start_date < config.start_date:
        raise ValueError("trade_start_date cannot be earlier than start_date")
    if config.end_date < config.start_date:
        raise ValueError("end_date cannot be earlier than start_date")

    actual_rows = _load_actual_rate_rows(database, config)
    forecast_rows = _forecast_rate_rows(actual_rows, config)
    key_spread, non_key_spread = _direct_transfer_spreads(database, config)
    trade_rows = _actual_strategy_trade_rows(database, config)
    strategy_id = f"actual_strategy_{config.scenario_id}"

    with database.transaction() as connection:
        connection.execute(
            """
            DELETE FROM scenario_rate_paths
            WHERE scenario_id=? AND as_of_date=?
            """,
            (config.scenario_id, config.as_of_date.isoformat()),
        )
        connection.execute(
            """
            DELETE FROM actual_strategy_trades
            WHERE scenario_id=? AND as_of_date=?
            """,
            (config.scenario_id, config.as_of_date.isoformat()),
        )
        connection.executemany(
            """
            INSERT INTO scenario_rate_paths (
                scenario_id, as_of_date, path_kind, rate_date, rate_type,
                tenor, rate_value, source_note
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            actual_rows + forecast_rows,
        )
        connection.executemany(
            """
            INSERT INTO actual_strategy_trades (
                strategy_id, trade_id, scenario_id, as_of_date, trade_date,
                trade_type, project_code, source, bill_type, face_value_cents,
                buy_rate, issue_date, contractual_maturity_date,
                adjusted_maturity_date, is_key_sector, bill_weight,
                source_note
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                (strategy_id, *row)
                for row in trade_rows
            ],
        )

    face_value = sum(row[8] for row in trade_rows) / 100.0
    return ScenarioGenerationSummary(
        scenario_id=config.scenario_id,
        as_of_date=config.as_of_date,
        start_date=config.start_date,
        end_date=config.end_date,
        actual_rate_path_rows=len(actual_rows),
        forecast_rate_path_rows=len(forecast_rows),
        actual_strategy_trade_rows=len(trade_rows),
        actual_strategy_face_value=face_value,
        direct_spread_key_sector=key_spread,
        direct_spread_non_key_sector=non_key_spread,
    )


def export_scenario_tables(
    database: BillDatabase,
    config: ScenarioGenerationConfig,
    summary: ScenarioGenerationSummary,
    export_dir: str | Path,
) -> list[Path]:
    output = Path(export_dir)
    output.mkdir(parents=True, exist_ok=True)
    exported = [
        _export_query(
            database,
            output / "scenario_rate_paths.csv",
            """
            SELECT scenario_id, as_of_date, path_kind, rate_date, rate_type,
                   tenor, rate_value, source_note
            FROM scenario_rate_paths
            WHERE scenario_id=? AND as_of_date=?
            ORDER BY path_kind, rate_date, rate_type, tenor
            """,
            (config.scenario_id, config.as_of_date.isoformat()),
        ),
        _export_query(
            database,
            output / "actual_strategy_trades.csv",
            """
            SELECT strategy_id, trade_id, scenario_id, as_of_date, trade_date,
                   trade_type, project_code, source, bill_type,
                   face_value_cents, buy_rate, issue_date,
                   contractual_maturity_date, adjusted_maturity_date,
                   is_key_sector, bill_weight, source_note
            FROM actual_strategy_trades
            WHERE scenario_id=? AND as_of_date=?
            ORDER BY trade_date, trade_id
            """,
            (config.scenario_id, config.as_of_date.isoformat()),
        ),
    ]
    summary_path = output / "scenario_generation_summary.csv"
    with summary_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "scenario_id",
                "as_of_date",
                "start_date",
                "end_date",
                "actual_rate_path_rows",
                "forecast_rate_path_rows",
                "actual_strategy_trade_rows",
                "actual_strategy_face_value",
                "direct_spread_key_sector",
                "direct_spread_non_key_sector",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "scenario_id": summary.scenario_id,
                "as_of_date": summary.as_of_date.isoformat(),
                "start_date": summary.start_date.isoformat(),
                "end_date": summary.end_date.isoformat(),
                "actual_rate_path_rows": summary.actual_rate_path_rows,
                "forecast_rate_path_rows": summary.forecast_rate_path_rows,
                "actual_strategy_trade_rows": summary.actual_strategy_trade_rows,
                "actual_strategy_face_value": f"{summary.actual_strategy_face_value:.2f}",
                "direct_spread_key_sector": f"{summary.direct_spread_key_sector:.8f}",
                "direct_spread_non_key_sector": f"{summary.direct_spread_non_key_sector:.8f}",
            }
        )
    exported.append(summary_path)
    return exported


def _load_actual_rate_rows(
    database: BillDatabase,
    config: ScenarioGenerationConfig,
) -> list[tuple[str, str, str, str, str, str, float, str]]:
    connection = database.connect()
    try:
        rows = connection.execute(
            """
            SELECT rate_date, rate_type, tenor, rate_value, source
            FROM rates
            WHERE rate_date BETWEEN ? AND ?
              AND rate_type IN ('TRANSFER','DR001','NCD')
            ORDER BY rate_date, rate_type, tenor
            """,
            (config.start_date.isoformat(), config.end_date.isoformat()),
        ).fetchall()
    finally:
        connection.close()
    grouped: dict[tuple[str, str], list[tuple[date, float, str]]] = {}
    for row in rows:
        grouped.setdefault((row["rate_type"], row["tenor"]), []).append(
            (
                date.fromisoformat(row["rate_date"]),
                float(row["rate_value"]),
                str(row["source"] or "rates"),
            )
        )

    output: list[tuple[str, str, str, str, str, str, float, str]] = []
    for (rate_type, tenor), observations in sorted(grouped.items()):
        observations.sort(key=lambda item: item[0])
        index = 0
        last_value, last_source = observations[0][1], observations[0][2]
        for current in _days(config.start_date, config.end_date):
            while (
                index + 1 < len(observations)
                and observations[index + 1][0] <= current
            ):
                index += 1
                last_value, last_source = observations[index][1], observations[index][2]
            if observations[index][0] > current:
                last_value, last_source = observations[index][1], observations[index][2]
            output.append(
                (
                    config.scenario_id,
                    config.as_of_date.isoformat(),
                    "actual",
                    current.isoformat(),
                    rate_type,
                    tenor,
                    last_value,
                    f"actual_filled:{last_source}",
                )
            )
    return output


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _forecast_rate_rows(
    actual_rows: list[tuple[str, str, str, str, str, str, float, str]],
    config: ScenarioGenerationConfig,
) -> list[tuple[str, str, str, str, str, str, float, str]]:
    rng = random.Random(config.seed)
    grouped: dict[tuple[str, str], list[tuple[str, float]]] = {}
    for row in actual_rows:
        grouped.setdefault((row[4], row[5]), []).append((row[3], row[6]))

    output: list[tuple[str, str, str, str, str, str, float, str]] = []
    for (rate_type, tenor), observations in sorted(grouped.items()):
        values = [value for _, value in observations]
        level = values[0]
        bias = _bias_for(rate_type, tenor)
        amplitude = _noise_amplitude_for(rate_type)
        for index, (rate_date, actual) in enumerate(observations):
            level = 0.82 * level + 0.18 * actual
            cycle = math.sin((index + len(tenor) * 3) / 18.0) * amplitude * 0.40
            noise = rng.uniform(-amplitude, amplitude)
            forecast = max(0.0001, level + bias + cycle + noise)
            anchor = min(max(forecast, actual - 0.0015), actual + 0.0015)
            output.append(
                (
                    config.scenario_id,
                    config.as_of_date.isoformat(),
                    "forecast",
                    rate_date,
                    rate_type,
                    tenor,
                    round(anchor, 6),
                    "simulated_forecast:smoothed_actual_bounded_noise",
                )
            )
    return output


def _actual_strategy_trade_rows(
    database: BillDatabase,
    config: ScenarioGenerationConfig,
) -> list[tuple]:
    connection = database.connect()
    try:
        rows = connection.execute(
            """
            SELECT id, project_code, source, bill_type, face_value_cents,
                   buy_rate, buy_date, issue_date,
                   contractual_maturity_date, adjusted_maturity_date,
                   is_key_sector, bill_weight
            FROM bills
            WHERE buy_date BETWEEN ? AND ?
              AND (
                    source='direct'
                    OR (source='transfer' AND bill_type='commercial')
              )
            ORDER BY buy_date, id
            """,
            (config.start_date.isoformat(), config.end_date.isoformat()),
        ).fetchall()
    finally:
        connection.close()

    if not rows:
        return []

    donor_by_date: dict[date, list] = {}
    for row in rows:
        donor_by_date.setdefault(date.fromisoformat(row["buy_date"]), []).append(row)
    donor_dates = sorted(donor_by_date)

    rng = random.Random(config.seed + 97)
    output = []
    for day_index, trade_date in enumerate(_days(config.trade_start_date, config.end_date)):
        template_date = donor_dates[day_index % len(donor_dates)]
        shift_days = (trade_date - template_date).days
        for row_index, row in enumerate(donor_by_date[template_date]):
            amount_factor = min(1.08, max(0.92, 1.0 + rng.uniform(-0.055, 0.055)))
            amount_cents = max(1, round(int(row["face_value_cents"]) * amount_factor))
            rate_shift = rng.uniform(-0.00012, 0.00012)
            buy_rate = max(0.0, round(float(row["buy_rate"]) + rate_shift, 6))
            contractual = date.fromisoformat(row["contractual_maturity_date"]) + timedelta(days=shift_days)
            adjusted = date.fromisoformat(row["adjusted_maturity_date"]) + timedelta(days=shift_days)
            if adjusted <= trade_date:
                remaining_days = max(
                    30,
                    (date.fromisoformat(row["adjusted_maturity_date"]) - template_date).days,
                )
                adjusted = trade_date + timedelta(days=remaining_days)
                contractual = adjusted
            trade_id = _stable_id(
                config.scenario_id,
                str(day_index),
                str(row_index),
                str(row["id"]),
                trade_date.isoformat(),
            )
            output.append(
                (
                    trade_id,
                    config.scenario_id,
                    config.as_of_date.isoformat(),
                    trade_date.isoformat(),
                    "buy",
                    int(row["project_code"]),
                    row["source"],
                    row["bill_type"],
                    amount_cents,
                    buy_rate,
                    _shift_iso_date(row["issue_date"], shift_days),
                    contractual.isoformat(),
                    adjusted.isoformat(),
                    int(row["is_key_sector"]),
                    float(row["bill_weight"]),
                    (
                        "simulated_actual_strategy:"
                        f"template_date={template_date.isoformat()};donor_bill={row['id']}"
                    ),
                )
            )
    return output


def _direct_transfer_spreads(
    database: BillDatabase,
    config: ScenarioGenerationConfig,
    lookback_days: int = 30,
) -> tuple[float, float]:
    start = config.start_date
    end = min(config.end_date, start + timedelta(days=lookback_days - 1))
    curve = _nearest_transfer_curve(database, start, end)
    connection = database.connect()
    try:
        rows = connection.execute(
            """
            SELECT buy_date, buy_rate, face_value_cents, is_key_sector
            FROM bills
            WHERE source='direct' AND buy_date BETWEEN ? AND ?
            ORDER BY buy_date
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()
    finally:
        connection.close()

    spreads: dict[int, list[float]] = {0: [], 1: []}
    weighted: dict[int, list[float]] = {0: [], 1: []}
    for row in rows:
        buy_date = date.fromisoformat(row["buy_date"])
        base_rate = curve.get(buy_date)
        if base_rate is None:
            continue
        amount = max(1.0, int(row["face_value_cents"]) / 100.0)
        key = int(row["is_key_sector"])
        spreads[key].append((float(row["buy_rate"]) - base_rate) * amount)
        weighted[key].append(amount)

    def avg(key: int) -> float:
        if weighted[key]:
            return sum(spreads[key]) / sum(weighted[key])
        all_rates = [value for values in spreads.values() for value in values]
        all_weights = [value for values in weighted.values() for value in values]
        return sum(all_rates) / sum(all_weights) if all_weights else 0.0

    return avg(1), avg(0)


def _nearest_transfer_curve(
    database: BillDatabase,
    start: date,
    end: date,
) -> dict[date, float]:
    connection = database.connect()
    try:
        rows = connection.execute(
            """
            SELECT rate_date, rate_value
            FROM rates
            WHERE rate_type='TRANSFER'
              AND tenor IN ('1M','3M','6M')
              AND rate_date BETWEEN ? AND ?
            ORDER BY rate_date, CASE tenor WHEN '1M' THEN 1 WHEN '3M' THEN 2 ELSE 3 END
            """,
            (start.isoformat(), end.isoformat()),
        ).fetchall()
    finally:
        connection.close()
    output: dict[date, float] = {}
    for row in rows:
        current = date.fromisoformat(row["rate_date"])
        output.setdefault(current, float(row["rate_value"]))
    return output


def _bias_for(rate_type: str, tenor: str) -> float:
    if rate_type == "TRANSFER":
        return {
            "1M": 0.00008,
            "3M": 0.00005,
            "6M": 0.00003,
        }.get(tenor, 0.00004)
    if rate_type == "NCD":
        return 0.00006
    return -0.00003


def _noise_amplitude_for(rate_type: str) -> float:
    if rate_type == "TRANSFER":
        return 0.00018
    if rate_type == "NCD":
        return 0.00015
    return 0.00012


def _stable_id(*parts: str) -> str:
    payload = "|".join(parts).encode("utf-8")
    return "AST" + hashlib.sha256(payload).hexdigest()[:24].upper()


def _shift_iso_date(value: str | None, shift_days: int) -> str | None:
    if not value:
        return None
    return (date.fromisoformat(value) + timedelta(days=shift_days)).isoformat()


def _export_query(
    database: BillDatabase,
    path: Path,
    sql: str,
    params: tuple[str, str],
) -> Path:
    connection = database.connect()
    try:
        rows = connection.execute(sql, params).fetchall()
    finally:
        connection.close()
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        if not rows:
            handle.write("")
            return path
        writer = csv.DictWriter(handle, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(dict(row) for row in rows)
    return path
