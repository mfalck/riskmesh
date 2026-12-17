"""A unit's own org. number (e.g. from SAP): unique among the units that exist; the GUID never changes."""
import io

import pytest

from riskmesh.domain.errors import ConflictError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


@pytest.fixture
def svc():
    return RiskService(MemoryRepository())


def test_an_org_number_is_unique_among_the_units_that_exist(svc):
    it = svc.create_business_unit("IT", code="10010")
    with pytest.raises(ConflictError, match="already used by 'IT'"):
        svc.create_business_unit("Finance", code=" 10010 ")
    fin = svc.create_business_unit("Finance", code="10020")
    with pytest.raises(ConflictError, match="10010"):
        svc.update_business_unit(fin.id, code="10010")
    svc.close_business_unit(it.id)
    again = svc.create_business_unit("IT Operations", code="10010")   # the closed unit's number is free again
    assert again.id != it.id and svc.get_business_unit(it.id).code == "10010"


def test_the_guid_stays_when_name_and_org_number_change(svc):
    unit = svc.create_business_unit("IT", code="10010")
    guid, number = unit.id, unit.number
    changed = svc.update_business_unit(unit.id, name="Technology", code="20010")
    assert (changed.id, changed.number) == (guid, number) and len(guid) == 36


def test_a_sheet_finds_the_unit_by_its_org_number(svc):
    svc.create_business_unit("IT", code="10010")
    match_unit, _ = svc._matchers()
    unit, problem = match_unit("10010")
    assert unit.name == "IT" and problem is None


def test_the_workbook_hides_the_guid_and_reads_older_headers(svc):
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook
    svc.create_business_unit("IT", code="10010")
    wb = load_workbook(io.BytesIO(svc.export_excel()))
    ws = wb["Organisation"]
    assert ws["A1"].value == "ID" and ws.column_dimensions["A"].hidden
    headers = [c.value for c in ws[1]]
    assert "Org. number" in headers
    ws.cell(row=1, column=headers.index("Org. number") + 1, value="Code")       # a workbook from before
    ws.cell(row=2, column=headers.index("Org. number") + 1, value="10099")
    out = io.BytesIO()
    wb.save(out)
    svc.import_excel(out.getvalue())
    assert svc.list_business_units()[0].code == "10099"


def test_an_import_with_the_same_org_number_twice_is_refused(svc):
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook
    svc.create_business_unit("IT", code="10010")
    svc.create_business_unit("Finance", code="10020")
    wb = load_workbook(io.BytesIO(svc.export_excel()))
    ws = wb["Organisation"]
    col = [c.value for c in ws[1]].index("Org. number") + 1
    for r in (2, 3):
        ws.cell(row=r, column=col, value="10010")
    out = io.BytesIO()
    wb.save(out)
    with pytest.raises(ConflictError, match=r"Org\. numbers used by more than one unit: 10010"):
        svc.import_excel(out.getvalue())
