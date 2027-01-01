"""Users' text in workbooks and CSV files stays text, and reads back exactly as it was."""

import csv
import io
import re
from pathlib import Path

import pytest
from openpyxl import load_workbook

import riskmesh
from riskmesh.domain.models import PeriodFact
from riskmesh.services import RiskService
from riskmesh.services.reporting import facts_to_csv
from riskmesh.services.spreadsheet import csv_value
from riskmesh.storage import MemoryRepository

TEXTS = ['=1+1', '=HYPERLINK("http://example.invalid","click")', "+1+1", "-1+1", "@SUM(1)", "＝1+1", "#N/A", "=", "-5"]


def build(text):
    svc = RiskService(MemoryRepository())
    person = svc.create_person(text, email=text)
    unit = svc.create_business_unit(text, description=text, risk_owner_id=person.id)
    supplier = svc.create_supplier(text)
    service = svc.create_service(unit.id, text, supplier_ids=[supplier.id], data_locations=[text.replace(",", "")])  # lists are split at commas
    customer = svc.create_customer(text, service_ids=[service.id], regulations=["DORA"])
    risk = svc.create_risk(unit.id, text, service_ids=[service.id], owner_id=person.id, description=text,
                           frequency={"type": "poisson", "rate": 1}, impact={"dist": "fixed", "value": 10})
    svc.create_control(unit.id, text, risk_ids=[risk.id])
    return svc, customer


@pytest.mark.parametrize("text", TEXTS)
def test_no_cell_in_any_workbook_is_a_formula(text):
    svc, customer = build(text)
    for content in (svc.export_excel(), svc.export_excel(internal_analysis_for=customer.id),
                    svc.export_customer_workbook(customer.id), svc.export_dora_extract(customer.id)):
        cells = [c for ws in load_workbook(io.BytesIO(content)) for row in ws.iter_rows() for c in row]
        found = [c for c in cells if c.value == text]
        assert found and all(c.data_type == "s" for c in found)
        assert not [c.coordinate for c in cells if c.data_type in ("f", "e")]
        if text != "#N/A":  # stays text when it is edited in the spreadsheet
            assert all(c.quotePrefix for c in found)


@pytest.mark.parametrize("text", TEXTS)
def test_a_workbook_with_such_text_is_read_back_unchanged(text):
    svc, _ = build(text)
    before = svc.export_data()
    content = svc.export_excel()
    changes = svc.import_excel(content, dry_run=True)["changes"]
    assert not [k for k, c in changes.items() if c["created"] or c["updated"] or c["removed"]]
    svc.import_excel(content, replace=True)
    assert svc.export_data() == before


def test_numbers_stay_numbers():
    svc, _ = build("Plain")
    cells = [c for ws in load_workbook(io.BytesIO(svc.export_excel())) for row in ws.iter_rows() for c in row]
    assert any(c.data_type == "n" and c.value == 10 for c in cells)
    assert not any(c.quotePrefix for c in cells if c.value == "Plain")
    assert csv_value(-5.5) == -5.5 and csv_value(None) is None and csv_value("a-b = c; d") == "a-b = c; d"


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
@pytest.mark.parametrize("text", [*TEXTS, "x;=1+1", "x\t=1+1", "x\r\n=1+1", "x; =1+1", 'x;"=1+1"', " =1+1", "\t=1+1",
                                  '"=1+1', "x;y;@SUM(1)"])
def test_no_cell_in_the_csv_is_a_formula_whatever_it_is_split_at(text, delimiter):
    fact = PeriodFact(period_key="2026-10", period_end="2026-10-31", level="unit", name=text, category=text, p50=-5.5)
    content = facts_to_csv([fact])
    assert content.startswith("﻿")
    for line in csv.reader(io.StringIO(content[1:], newline=""), delimiter=delimiter):
        for cell in line:
            if not re.fullmatch(r"-?[\d.]+", cell) or text == cell:
                assert cell.strip().strip('"').strip()[:1] not in tuple("=+-@＝") or cell == "", (cell, line)
    if delimiter == ",":
        row = next(csv.DictReader(io.StringIO(content[1:], newline="")))
        assert row["p50"] == "-5.5" and row["name"].replace("'", "") == text
    if delimiter == ";":
        danish = facts_to_csv([fact], danish_excel=True)
        row = next(csv.DictReader(io.StringIO(danish[1:], newline=""), delimiter=";"))
        assert row["p50"] == "-5,5" and row["name"].replace("'", "") == text


def test_every_export_uses_the_safe_functions():
    """A new export cannot write users' text directly to a workbook or a CSV file by accident."""
    makes_files = re.compile(r"\bWorkbook\(\)|csv\.(writer|DictWriter)\(|\bCsvWriter\(")
    found = set()
    for path in Path(riskmesh.__file__).parent.rglob("*.py"):
        code = path.read_text(encoding="utf-8")
        if path.name != "spreadsheet.py" and makes_files.search(code):      # which has the functions
            found.add(path.name)
            assert "spreadsheet import" in code, path
            assert not re.search(r"\b(ws|s|sheet)\.append\(|\.cell\([^)]*value=(?!cls\.__name__)", code), path
    assert found == {"excel.py", "dora.py", "reporting.py", "assess.py", "sheet_import.py", "anonymize.py", "frameworks.py",
                     "register.py"}
