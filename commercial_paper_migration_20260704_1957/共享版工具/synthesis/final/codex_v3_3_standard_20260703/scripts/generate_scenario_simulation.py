from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from bill_agent.db import BillDatabase
from bill_agent.scenario_data import (
    ScenarioGenerationConfig,
    export_scenario_tables,
    generate_scenario_simulation,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate scenario actual/forecast rates and simulated actual strategy trades."
    )
    parser.add_argument(
        "--database",
        default=str(ROOT / "data" / "strategy_1231_v2_reimport_181d_solutiontarget1.sqlite"),
        help="SQLite database to update.",
    )
    parser.add_argument(
        "--scenario-id",
        default="baseline_20241231_actual_vs_forecast",
    )
    parser.add_argument("--as-of-date", default="2024-12-31")
    parser.add_argument("--start-date", default="2025-01-01")
    parser.add_argument("--end-date", default="2026-05-31")
    parser.add_argument("--trade-start-date", default="2025-01-02")
    parser.add_argument("--seed", type=int, default=20241231)
    parser.add_argument(
        "--export-dir",
        default=str(ROOT / "reports" / "scenario_baseline_20241231"),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    database = BillDatabase(args.database)
    database.initialize()
    config = ScenarioGenerationConfig(
        scenario_id=args.scenario_id,
        as_of_date=date.fromisoformat(args.as_of_date),
        start_date=date.fromisoformat(args.start_date),
        end_date=date.fromisoformat(args.end_date),
        trade_start_date=date.fromisoformat(args.trade_start_date),
        seed=args.seed,
    )
    summary = generate_scenario_simulation(database, config)
    exported = export_scenario_tables(database, config, summary, args.export_dir)
    print(f"scenario_id={summary.scenario_id}")
    print(f"actual_rate_path_rows={summary.actual_rate_path_rows}")
    print(f"forecast_rate_path_rows={summary.forecast_rate_path_rows}")
    print(f"actual_strategy_trade_rows={summary.actual_strategy_trade_rows}")
    print(f"actual_strategy_face_value={summary.actual_strategy_face_value:.2f}")
    print(f"direct_spread_key_sector={summary.direct_spread_key_sector:.8f}")
    print(f"direct_spread_non_key_sector={summary.direct_spread_non_key_sector:.8f}")
    for path in exported:
        print(f"exported={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
