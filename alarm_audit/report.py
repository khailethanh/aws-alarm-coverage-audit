"""Write findings to an Excel workbook: one summary sheet plus one sheet per status."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .coverage import Finding

STATUS_FILL = {
    "MISSING": "F8D7DA",
    "NO_ACTIONS": "FFF3CD",
    "THRESHOLD_MISMATCH": "FFE5B4",
    "OK": "D4EDDA",
}
COLUMNS = ["account_id", "resource_type", "resource_id", "resource_name",
           "metric_name", "status", "detail", "alarm_names"]


def _write_sheet(ws, rows: list[Finding]) -> None:
    ws.append(COLUMNS)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for f in rows:
        ws.append([asdict(f)[c] for c in COLUMNS])
        fill = STATUS_FILL.get(f.status)
        if fill:
            ws.cell(row=ws.max_row, column=COLUMNS.index("status") + 1).fill = \
                PatternFill("solid", fgColor=fill)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(COLUMNS, start=1):
        width = max([len(col)] + [len(str(asdict(f)[col])) for f in rows[:500]])
        ws.column_dimensions[get_column_letter(i)].width = min(width + 2, 60)


def write_report(findings: list[Finding], path: str) -> None:
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.append(["resource_type", "status", "count"])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    counts = Counter((f.resource_type, f.status) for f in findings)
    for (rtype, status), n in sorted(counts.items()):
        summary.append([rtype, status, n])

    for status in ("MISSING", "NO_ACTIONS", "THRESHOLD_MISMATCH", "OK"):
        rows = [f for f in findings if f.status == status]
        if rows:
            _write_sheet(wb.create_sheet(status.title().replace("_", "")), rows)
    wb.save(path)
