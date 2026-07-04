"""命令行入口：建库与实际Excel导入。"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .application import BillAgentService
from .china_holidays import DEFAULT_CHINA_CALENDAR
from .config import build_constraint_schedule, load_runtime_config
from .db import BillDatabase
from .loader import ExcelDataLoader
from .rates import RateRepository
from .simulation import SimulationRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="票据买卖智能体")
    subparsers = parser.add_subparsers(dest="command", required=True)
    import_parser = subparsers.add_parser("import-data")
    import_parser.add_argument("--data-dir", type=Path, required=True)
    import_parser.add_argument("--database", type=Path, required=True)
    import_parser.add_argument("--batch-size", type=int, default=10_000)
    simulate_parser = subparsers.add_parser("simulate")
    simulate_parser.add_argument("--database", type=Path, required=True)
    simulate_parser.add_argument(
        "--start",
        type=date.fromisoformat,
        required=True,
    )
    simulate_parser.add_argument(
        "--end",
        type=date.fromisoformat,
        required=True,
    )
    simulate_parser.add_argument("--initial-cash", type=float, default=0.0)
    simulate_parser.add_argument(
        "--evaluation-end",
        type=date.fromisoformat,
    )
    return parser


def import_data(args: argparse.Namespace) -> int:
    database = BillDatabase(args.database)
    database.initialize()
    loader = ExcelDataLoader(
        database,
        DEFAULT_CHINA_CALENDAR,
        batch_size=args.batch_size,
    )
    data_dir: Path = args.data_dir
    reports = [
        loader.load_initial_holdings(data_dir / "20241231-actual.xlsx"),
        loader.load_direct_discount(
            data_dir / "20250101-20260531 实际直贴.xlsx"
        ),
        loader.load_passive_commercial_transfer(
            data_dir / "商票买入明细.xlsx"
        ),
    ]
    rate_changes = {
        "DR001_NCD": loader.load_dr001_and_ncd(
            data_dir / "DR001和NCD.xlsx"
        ),
        "TRANSFER": loader.load_transfer_rates(
            data_dir / "【2025-202605】票交所国股收益率.xlsx"
        ),
    }
    print(
        json.dumps(
            {
                "bill_imports": [asdict(report) for report in reports],
                "rate_rows_changed": rate_changes,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def simulate(args: argparse.Namespace) -> int:
    database = BillDatabase(args.database)
    config = load_runtime_config(database)
    evaluation_end = args.evaluation_end or config.evaluation_end or args.end
    service = BillAgentService(
        database,
        DEFAULT_CHINA_CALENDAR,
        rate_repository=RateRepository(database),
        score_weights=config.score_weights,
    )
    runner = SimulationRunner(
        database,
        service,
        lambda day, horizon: build_constraint_schedule(
            config,
            day,
            horizon,
            evaluation_end=evaluation_end,
        ),
        horizon_days=config.horizon_days,
        evaluation_end=evaluation_end,
    )
    rows = runner.run(
        args.start,
        args.end,
        initial_cash=args.initial_cash,
    )
    print(
        json.dumps(
            [asdict(row) for row in rows],
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )
    return 0


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "import-data":
        return import_data(args)
    if args.command == "simulate":
        return simulate(args)
    raise AssertionError("未知命令")


if __name__ == "__main__":
    raise SystemExit(main())
