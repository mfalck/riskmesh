"""Invented files for the tests: no name, figure or company here is real."""
import io
from datetime import date

from openpyxl import Workbook

from mesh_erm_eval.contracts import EXERCISE, Scope
from mesh_erm_eval.ingest.excel_loader import Options, load

AS_OF = date(2026, 12, 31)
SCOPE = Scope("fjordby", "drift", EXERCISE)


def book(sheets, change=None):
    """{sheet name: rows} as the bytes of a workbook; `change` can merge cells or set formats before it is saved."""
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    if change:
        change(wb)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def read(sheets, change=None, scope=SCOPE, **options):
    return load([("test.xlsx", book(sheets, change))], scope, AS_OF, Options(**options))


def reasons(data):
    return {(q.row, q.column): q.reason for q in data.quarantine}
