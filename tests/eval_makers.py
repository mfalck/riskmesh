"""Invented files for the tests: no name, figure or company here is real."""
import io
import re
import zipfile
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
    # the same rows give the same bytes, so that a snapshot's hash follows what the sheets say and not the clock
    same = io.BytesIO()
    with zipfile.ZipFile(out) as z, zipfile.ZipFile(same, "w") as to:
        for name in z.namelist():
            part = z.read(name)
            if name == "docProps/core.xml":
                part = re.sub(rb"\d{4}-\d\d-\d\dT[\d:]+Z", b"2026-01-01T00:00:00Z", part)
            to.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), part)
    return same.getvalue()


def read(sheets, change=None, scope=SCOPE, **options):
    return load([("test.xlsx", book(sheets, change))], scope, AS_OF, Options(**options))


def reasons(data):
    return {(q.row, q.column): q.reason for q in data.quarantine}
