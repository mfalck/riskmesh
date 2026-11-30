"""
Writing users' text to files that are opened in a spreadsheet.

A name such as =HYPERLINK(...) must stay text: in a workbook or CSV file it would otherwise run as a
formula on the computer of whoever opens it, also at a customer. Use these functions for every
workbook and CSV file; never give a spreadsheet library or csv.writer a user's text directly.
"""

import re
from typing import Any, Iterable

FORMULA_START = "=+-@＝＋－＠"  # also the full-width forms, which some programs accept

# A spreadsheet may split a CSV file at other characters than the comma (Danish Excel uses ;), so
# text after one of them can start a cell of its own. Quotes and spaces in front make no difference.
_CSV_FORMULA = re.compile(rf'(^|[;\t\r\n])(?=[\s"]*[{re.escape(FORMULA_START)}])')


def csv_value(value: Any) -> Any:
    """A value for csv.writer: text gets a ' wherever a spreadsheet could read a formula; numbers are unchanged."""
    return _CSV_FORMULA.sub(r"\1'", value) if isinstance(value, str) else value


def set_value(cell: Any, value: Any) -> None:
    """Sets an openpyxl cell. Text is always stored as text, and reads back exactly as it was."""
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"  # openpyxl makes text that starts with = a formula
        if value.lstrip()[:1] in tuple(FORMULA_START):
            cell.quotePrefix = True  # stays text when someone edits the cell in the spreadsheet


def append_row(sheet: Any, values: Iterable[Any]) -> None:
    """Like sheet.append(values), but text is always stored as text."""
    from openpyxl.cell import Cell

    cells = []
    for value in values:
        cell = Cell(sheet, row=1, column=1)  # append() gives it its place
        set_value(cell, value)
        cells.append(cell)
    sheet.append(cells)
