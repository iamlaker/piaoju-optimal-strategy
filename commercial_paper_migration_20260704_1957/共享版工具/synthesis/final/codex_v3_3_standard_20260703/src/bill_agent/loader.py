"""五类Excel源表到SQLite的流式、幂等导入。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import openpyxl

from .aggregator import rate_bucket_low
from .calendar import BusinessCalendar
from .db import BillDatabase
from .domain import (
    PROJECT_CLASSIFICATION,
    Bill,
    BillType,
    Source,
    default_bill_weight,
)


@dataclass(slots=True)
class ImportReport:
    source_file: str
    read_rows: int = 0
    inserted_rows: int = 0
    skipped_existing_rows: int = 0
    quarantined_rows: int = 0
    face_value: float = 0.0


def parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        raise ValueError("日期为空")
    text = str(value).strip()[:10].replace("/", "-")
    return datetime.fromisoformat(text).date()


def stable_bill_id(
    source_file: str,
    source_sheet: str,
    source_row: int,
) -> str:
    payload = f"{source_file}|{source_sheet}|{source_row}".encode("utf-8")
    return "V" + hashlib.sha256(payload).hexdigest()[:24].upper()


def normalized_headers(row: Iterable[Any]) -> list[str]:
    return [str(value).strip() if value is not None else "" for value in row]


def _first_present(row: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    return default


def _rate_decimal(value: Any) -> float:
    rate = float(value)
    return rate / 100.0 if rate > 0.20 else rate


def _bool_flag(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        text = value.strip()
        if text in {"是", "Y", "y", "true", "True", "1"}:
            return True
        if text in {"否", "N", "n", "false", "False", "0", ""}:
            return False
    return bool(int(value)) if isinstance(value, (int, float)) else bool(value)


def _bill_weight(
    row: dict[str, Any],
    source: Source,
    bill_type: BillType,
) -> float:
    value = _first_present(row, "票据权重")
    if value is None:
        return default_bill_weight(source, bill_type)
    return float(value)


class ExcelDataLoader:
    def __init__(
        self,
        database: BillDatabase,
        business_calendar: BusinessCalendar,
        *,
        batch_size: int = 10_000,
    ):
        self.database = database
        self.business_calendar = business_calendar
        self.batch_size = batch_size

    def load_initial_holdings(self, path: str | Path) -> ImportReport:
        return self._load_bills(path, self._adapt_initial_holding)

    def load_direct_discount(self, path: str | Path) -> ImportReport:
        return self._load_bills(path, self._adapt_direct_discount)

    def load_passive_commercial_transfer(self, path: str | Path) -> ImportReport:
        return self._load_bills(path, self._adapt_passive_transfer)

    def _load_bills(
        self,
        path: str | Path,
        adapter: Callable[[dict[str, Any], str, str, int], Bill],
    ) -> ImportReport:
        source_path = Path(path)
        workbook = openpyxl.load_workbook(
            source_path,
            read_only=True,
            data_only=True,
        )
        sheet = workbook.active
        rows = sheet.iter_rows(values_only=True)
        headers = normalized_headers(next(rows))
        report = ImportReport(source_path.name)
        batch: list[tuple[Bill, str, str, int, str | None]] = []
        quarantined: list[tuple[str, str, int, str, str, str]] = []

        def flush() -> None:
            if batch:
                inserted = self.database.insert_bills_batch(batch)
                report.inserted_rows += inserted
                report.skipped_existing_rows += len(batch) - inserted
                batch.clear()
            if quarantined:
                report.quarantined_rows += self.database.quarantine_rows(
                    quarantined
                )
                quarantined.clear()

        try:
            for source_row, values in enumerate(rows, start=2):
                if not any(value is not None for value in values):
                    continue
                report.read_rows += 1
                payload = dict(zip(headers, values))
                try:
                    bill = adapter(
                        payload,
                        source_path.name,
                        sheet.title,
                        source_row,
                    )
                    quality_flag = (
                        "MISSING_ISSUE_DATE"
                        if bill.issue_date is None
                        else None
                    )
                    batch.append(
                        (
                            bill,
                            source_path.name,
                            sheet.title,
                            source_row,
                            quality_flag,
                        )
                    )
                    report.face_value += bill.face_value
                except Exception as error:
                    quarantined.append(
                        (
                            source_path.name,
                            sheet.title,
                            source_row,
                            type(error).__name__,
                            str(error),
                            json.dumps(
                                payload,
                                ensure_ascii=False,
                                default=str,
                            ),
                        )
                    )
                if len(batch) + len(quarantined) >= self.batch_size:
                    flush()
            flush()
        finally:
            workbook.close()
        return report

    def _adapt_initial_holding(
        self,
        row: dict[str, Any],
        source_file: str,
        source_sheet: str,
        source_row: int,
    ) -> Bill:
        code = int(row["科目"])
        classification = PROJECT_CLASSIFICATION[code]
        buy_date = parse_date(
            _first_present(row, "原始起息日期", "买入日", "交易日期")
        )
        maturity = parse_date(row["借据到期日"])
        amount = float(_first_present(row, "借据余额", "票面金额"))
        return Bill(
            bill_id=stable_bill_id(
                source_file,
                source_sheet,
                source_row,
            ),
            project_code=code,
            source=classification.source,
            bill_type=classification.bill_type,
            face_value=amount,
            remaining_face_value=amount,
            buy_rate=rate_bucket_low(
                _rate_decimal(
                    _first_present(row, "票面利率", "借据当前执行利率/费率")
                )
            ),
            buy_date=buy_date,
            issue_date=None,
            contractual_maturity_date=maturity,
            adjusted_maturity_date=self.business_calendar.adjusted_maturity(
                maturity
            ),
            is_key_sector=_bool_flag(
                _first_present(row, "是否重点领域贷款", default=0)
            ),
            bill_weight=_bill_weight(row, classification.source, classification.bill_type),
            initial_fair_value_change=float(
                _first_present(row, "公允价值变动", default=0.0)
            ),
        )

    def _adapt_direct_discount(
        self,
        row: dict[str, Any],
        source_file: str,
        source_sheet: str,
        source_row: int,
    ) -> Bill:
        bill_type = (
            BillType.SILVER
            if str(row["票据类型"]).strip() == "银票"
            else BillType.COMMERCIAL
        )
        code = 12501 if bill_type is BillType.SILVER else 12502
        issue_date = parse_date(row["出票日"])
        buy_date = parse_date(_first_present(row, "交易日期", "买入日"))
        maturity = parse_date(row["到期日"])
        if buy_date >= maturity:
            raise ValueError("交易日必须早于票面到期日")
        return Bill(
            bill_id=stable_bill_id(
                source_file,
                source_sheet,
                source_row,
            ),
            project_code=code,
            source=Source.DIRECT,
            bill_type=bill_type,
            face_value=float(row["票面金额（元）"]),
            remaining_face_value=float(row["票面金额（元）"]),
            buy_rate=rate_bucket_low(float(row["利率（%）"]) / 100.0),
            buy_date=buy_date,
            issue_date=issue_date,
            contractual_maturity_date=maturity,
            adjusted_maturity_date=self.business_calendar.adjusted_maturity(
                maturity
            ),
            is_key_sector=_bool_flag(
                _first_present(row, "是否重点领域贷款", default=0)
            ),
            bill_weight=_bill_weight(row, Source.DIRECT, bill_type),
        )

    def _adapt_passive_transfer(
        self,
        row: dict[str, Any],
        source_file: str,
        source_sheet: str,
        source_row: int,
    ) -> Bill:
        code = int(row["科目号"])
        if code != 12602:
            raise ValueError("被动商票转贴文件只允许12602")
        issue_date = parse_date(row["出票日"])
        buy_date = parse_date(_first_present(row, "交易日期", "买入日"))
        maturity = parse_date(row["到期日"])
        return Bill(
            bill_id=stable_bill_id(
                source_file,
                source_sheet,
                source_row,
            ),
            project_code=code,
            source=Source.TRANSFER,
            bill_type=BillType.COMMERCIAL,
            face_value=float(row["票面金额"]),
            remaining_face_value=float(row["票面金额"]),
            buy_rate=rate_bucket_low(float(row["利率"]) / 100.0),
            buy_date=buy_date,
            issue_date=issue_date,
            contractual_maturity_date=maturity,
            adjusted_maturity_date=self.business_calendar.adjusted_maturity(
                maturity
            ),
            is_key_sector=_bool_flag(
                _first_present(row, "是否重点领域贷款", default=0)
            ),
            bill_weight=_bill_weight(
                row,
                Source.TRANSFER,
                BillType.COMMERCIAL,
            ),
        )

    def load_dr001_and_ncd(self, path: str | Path) -> int:
        source_path = Path(path)
        workbook = openpyxl.load_workbook(
            source_path,
            read_only=True,
            data_only=True,
        )
        sheet = workbook.active
        rows: list[tuple[str, str, str, float, int, str]] = []
        try:
            for values in sheet.iter_rows(min_row=6, values_only=True):
                if values[0] is None:
                    continue
                rate_date = parse_date(values[0]).isoformat()
                for index, value in enumerate(values[1:], start=1):
                    if value is None:
                        continue
                    if index == 1:
                        rate_type, tenor = "DR001", ""
                    else:
                        rate_type, tenor = "NCD", (
                            f"{index - 1}M" if index < 13 else "1Y"
                        )
                    rows.append(
                        (
                            rate_date,
                            rate_type,
                            tenor,
                            float(value) / 100.0,
                            0,
                            source_path.name,
                        )
                    )
        finally:
            workbook.close()
        return self.database.upsert_rates(rows)

    def load_transfer_rates(self, path: str | Path) -> int:
        source_path = Path(path)
        workbook = openpyxl.load_workbook(
            source_path,
            read_only=True,
            data_only=True,
        )
        sheet = workbook.active
        iterator = sheet.iter_rows(values_only=True)
        headers = normalized_headers(next(iterator))
        rows: list[tuple[str, str, str, float, int, str]] = []
        try:
            for values in iterator:
                if not any(value is not None for value in values):
                    continue
                rate_date = parse_date(values[0]).isoformat()
                for header, value in zip(headers[1:], values[1:]):
                    if value is None:
                        continue
                    tenor = header.replace("\n转贴", "").strip()
                    # 原文件已是小数；极端低值按用户确认原样保留。
                    rows.append(
                        (
                            rate_date,
                            "TRANSFER",
                            tenor,
                            rate_bucket_low(float(value)),
                            0,
                            source_path.name,
                        )
                    )
        finally:
            workbook.close()
        return self.database.upsert_rates(rows)
