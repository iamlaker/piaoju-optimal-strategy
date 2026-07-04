"""Excel多Sheet报告输出。"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .validator import ReplayResult


HEADER_FILL = PatternFill("solid", fgColor="17365D")
HEADER_FONT = Font(color="FFFFFF", bold=True)
HEADER_TRANSLATIONS = {
    "decision_date": "决策日期",
    "bill_id": "票据ID",
    "trade_type": "交易类型",
    "amount": "交易金额（元）",
    "market_rate": "市场利率",
    "realized_pnl": "已实现非息收入（元）",
    "score": "落票分数（同质组为0）",
    "group_key": "聚合组",
}


class ExcelReportWriter:
    def write(
        self,
        path: str | Path,
        *,
        trades: Sequence[Mapping[str, object]],
        fund_flows: Sequence[Mapping[str, object]],
        replay: ReplayResult,
        reconciliation: Sequence[Mapping[str, object]] = (),
    ) -> Path:
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        workbook = Workbook()
        workbook.remove(workbook.active)
        self._write_records(workbook, "买卖流水", trades)
        self._write_records(workbook, "资金流水", fund_flows)
        self._write_daily(workbook, replay)
        self._write_checks(workbook, replay)
        self._write_attribution(workbook, replay)
        self._write_records(workbook, "计划实际桥接", reconciliation)
        workbook.save(output)
        return output

    def _write_daily(self, workbook: Workbook, replay: ReplayResult) -> None:
        rows = [
            {
                "日期": item.day,
                "票据余额": item.bill_holding,
                "正现金": item.positive_cash,
                "总规模": item.bill_holding + item.positive_cash,
                "表内RWA": item.on_balance_rwa,
                "表外RWA": item.off_balance_rwa,
                "重点领域": item.key_sector_holding,
                "利息收入": item.interest_income,
                "非息收入": item.non_interest_income,
                "资金收益": item.funding_income,
                "负债成本": item.funding_cost,
                "当日净收益": item.daily_return,
            }
            for item in replay.daily
        ]
        self._write_records(workbook, "每日汇总", rows)

    def _write_checks(self, workbook: Workbook, replay: ReplayResult) -> None:
        rows = [
            {
                "约束": item.constraint,
                "日期": item.day,
                "实际值": item.actual,
                "关系": item.relation,
                "限额/目标": item.limit,
                "结果": "PASS" if item.passed else "FAIL",
            }
            for item in replay.checks
        ]
        rows.append(
            {
                "约束": "总状态",
                "日期": None,
                "实际值": None,
                "关系": None,
                "限额/目标": None,
                "结果": "PASS" if replay.all_constraints_pass else "FAIL",
            }
        )
        self._write_records(workbook, "约束校验", rows)

    def _write_attribution(
        self,
        workbook: Workbook,
        replay: ReplayResult,
    ) -> None:
        rows = [
            {"项目": "利息收入", "金额": replay.interest_income},
            {"项目": "非息收入", "金额": replay.non_interest_income},
            {"项目": "资金收益", "金额": replay.funding_income},
            {"项目": "负债成本", "金额": -replay.funding_cost},
            {"项目": "期初浮盈", "金额": -replay.initial_unrealized},
            {"项目": "期末浮盈", "金额": replay.terminal_unrealized},
            {"项目": "票据综合收益", "金额": replay.total_return},
        ]
        self._write_records(workbook, "收益归因", rows)

    def _write_records(
        self,
        workbook: Workbook,
        title: str,
        records: Sequence[Mapping[str, object]],
    ) -> None:
        sheet = workbook.create_sheet(title)
        sheet.sheet_view.showGridLines = False
        if not records:
            sheet["A1"] = "无数据"
            return
        headers = list(records[0].keys())
        display_headers = [
            HEADER_TRANSLATIONS.get(header, header)
            for header in headers
        ]
        sheet.append(display_headers)
        for record in records:
            sheet.append([record.get(header) for header in headers])
        for cell in sheet[1]:
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = Alignment(horizontal="center")
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for column_index, header in enumerate(display_headers, start=1):
            width = max(
                len(str(header)) + 2,
                min(
                    30,
                    max(
                        len(str(sheet.cell(row, column_index).value or ""))
                        for row in range(2, min(sheet.max_row, 200) + 1)
                    )
                    + 2,
                ),
            )
            sheet.column_dimensions[get_column_letter(column_index)].width = width
            for row in range(2, sheet.max_row + 1):
                cell = sheet.cell(row, column_index)
                if "日期" in str(header) and cell.value is not None:
                    cell.number_format = "yyyy-mm-dd"
                elif isinstance(cell.value, (int, float)):
                    cell.number_format = '#,##0.00;[Red](#,##0.00);-'
