"""An organisation's own assessment sheet in and out (docs/SHEET_IMPORT.md). Invented data only."""

import io

import pytest
from openpyxl import Workbook, load_workbook

from riskmesh.domain import sheet_import as sheet
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import ImportFile
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def workbook(rows, title="Risici", before=()):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in before:
        ws.append(r)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


DANISH = ["Risiko nr", "Risiko", "Afdeling", "Risikoejer", "Beskrivelse", "Sandsynlighed (1-5)",
          "Konsekvens (1-5)", "Restsandsynlighed", "Restkonsekvens", "Risikoscore", "Begrundelse"]


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    company = s.create_business_unit("Company")
    s.it = s.create_business_unit("IT", parent_id=company.id)
    s.hr = s.create_business_unit("HR", parent_id=company.id)
    s.anna = s.create_person("Anna Berg", email="anna@example.org")
    return s


def first_sheet(svc):
    return workbook([
        DANISH,
        ["R1", "Nedbrud af lønsystem", svc.it.number, "Anna Berg", "Lønnen kan ikke udbetales", 3, "4 - Stor",
         2, 4, None, "To nedbrud på fem år"],
        ["R2", "Fejl i rekruttering", "hr", "anna@example.org", None, "2", 2, None, None, None, None],
        ["R3", "Leverandør går konkurs", "IT", "Ukendt Person", None, None, None, None, None, "12", None],
        ["R4", "Phishing", "Salg", None, None, 4, 3, None, None, None, None],
        ["R5", "Halvt udfyldt", "IT", None, None, 3, None, None, None, None, None],
    ], before=[["Risikoregister 2026"], []])


def test_reading_recognises_danish_headers_and_says_what_each_row_is():
    content = workbook([DANISH, ["1", "A", "IT", None, None, "3 - Moderat", 2.0, None, None, None, None],
                        ["2", "B", "IT", None, None, None, None, None, None, "Rød", None],
                        ["3", "C", "IT", None, None, 6, 2, None, None, None, None]])
    read = sheet.read(content)
    assert read.columns["likelihood"] == "Sandsynlighed (1-5)" and read.columns["unit"] == "Afdeling"
    assert read.columns["score"] == "Risikoscore" and read.columns["residual_likelihood"] == "Restsandsynlighed"
    assert [r.kind for r in read.rows] == ["score", "draft", "error"]
    assert read.rows[0].values["likelihood"] == 3
    assert "whole level 1-5" in read.rows[2].problems[0]
    assert sheet.number("1.250.000,50") == 1_250_000.5 and sheet.number("1,250,000") == 1_250_000
    assert sheet.number("0,5") == 0.5 and sheet.number("25%") == 0.25 and sheet.number("10.000 kr.") == 10_000
    with pytest.raises(ValidationError, match="No sheet"):
        sheet.read(workbook([["Hello", "World"], [1, 2]]))


def test_the_preview_matches_departments_owners_and_says_what_would_happen(svc):
    p = svc.preview_sheet(first_sheet(svc), "register.xlsx")
    assert p["header_row"] == 3 and p["needs_scale_confirmation"]
    rows = {r["key"]: r for r in p["rows"]}
    assert rows["R1"]["action"] == "new" and rows["R1"]["unit"] == "IT" and rows["R1"]["owner"] == "Anna Berg"
    assert rows["R2"]["unit"] == "HR" and rows["R2"]["owner"] == "Anna Berg"          # by name, by email
    assert rows["R3"]["action"] == "draft" and rows["R3"]["score"] == "12"
    assert any("Unknown owner" in w for w in rows["R3"]["warnings"])
    assert rows["R4"]["action"] == "error" and "Unknown department 'Salg'" in rows["R4"]["problems"][0]
    assert rows["R5"]["action"] == "error" and "both likelihood and consequence" in rows["R5"]["problems"][0]
    assert p["counts"] == {"new": 2, "update": 0, "unchanged": 0, "draft": 1, "error": 2}
    assert p["scale"]["likelihood"][0]["level"] == 1 and "per event" in p["scale"]["consequence"][2]["text"]
    assert svc.list_risks() == [] and svc.repo.list(ImportFile) == []                # nothing stored


def test_levels_are_only_converted_when_the_scale_is_confirmed(svc):
    content = first_sheet(svc)
    with pytest.raises(ValidationError, match="confirm the scale"):
        svc.import_sheet(content, "register.xlsx")
    out = svc.import_sheet(content, "register.xlsx", confirm_scale=True, mapping_name="Risikoregister")
    assert len(out["created"]) == 2 and [d["name"] for d in out["drafts"]] == ["Leverandør går konkurs"]
    assert {e["row"] for e in out["errors"]} == {7, 8}
    risk = next(r for r in svc.list_risks() if r.name == "Nedbrud af lønsystem")
    assert risk.method == "iso27005" and risk.method_inputs["likelihood"] == 3
    assert risk.method_inputs["residual_consequence"] == 4 and risk.owner_id == svc.anna.id
    assert risk.method_inputs["rationale"] == "To nedbrud på fem år"
    src = risk.sheet_source
    assert src["row"] == 4 and src["key"] == "R1" and src["from_score"] and src["filename"] == "register.xlsx"
    assert src["scale"]["impact_bands"] == list(svc.scoring.impact_bands)
    archived = svc.repo.get(ImportFile, out["file_id"])
    assert archived.file_kind == "assessment_sheet" and archived.options["counts"]["draft"] == 1
    assert [d["name"] for d in svc.sheet_drafts()] == ["Leverandør går konkurs"]
    assert svc.sheet_mappings()[0]["name"] == "Risikoregister"
    with pytest.raises(ConflictError, match="already imported"):
        svc.import_sheet(content, "register.xlsx", confirm_scale=True)
    assert svc.verify_audit()["ok"]


def test_a_new_version_updates_the_same_risks_and_keeps_what_it_does_not_contain(svc):
    svc.import_sheet(first_sheet(svc), "v1.xlsx", confirm_scale=True)
    payroll = next(r for r in svc.list_risks() if r.name == "Nedbrud af lønsystem")
    v2 = workbook([["Risiko", "Afdeling", "Sandsynlighed", "Konsekvens"],
                   ["Nedbrud af lønsystem", "IT", 4, 4],
                   ["Fejl i rekruttering", "HR", 2, 2],
                   ["Nyt: tab af nøglemedarbejder", "HR", 3, 3]])
    p = svc.preview_sheet(v2)
    assert [r["action"] for r in p["rows"]] == ["update", "unchanged", "new"]
    assert p["rows"][0]["changes"] == ["estimates"]
    svc.import_sheet(v2, "v2.xlsx", confirm_scale=True)
    after = svc.get_risk(payroll.id)
    assert after.method_inputs["likelihood"] == 4
    assert after.method_inputs["residual_likelihood"] == 2                      # kept from version 1
    assert after.owner_id == svc.anna.id and after.description == "Lønnen kan ikke udbetales"
    assert after.sheet_source["filename"] == "v2.xlsx" and after.sheet_source["row"] == 2


def test_three_point_estimates_become_a_fair_assessment(svc):
    content = workbook([["Risk", "Department", "Frequency min", "Frequency likely", "Frequency max",
                         "Loss min", "Loss likely", "Loss max"],
                        ["Ransomware", "IT", 0.05, "0,2", 1, "100.000", "1.000.000", "10.000.000"]])
    p = svc.preview_sheet(content)
    assert not p["needs_scale_confirmation"] and p["rows"][0]["kind"] == "three_point"
    svc.import_sheet(content, "fair.xlsx")
    r = svc.list_risks()[0]
    assert r.method == "fair" and r.method_inputs["tef"] == {"min": 0.05, "mode": 0.2, "max": 1.0}
    assert r.method_inputs["primary_loss"]["max"] == 10_000_000 and not r.sheet_source["from_score"]


def test_columns_chosen_by_hand_are_saved_and_used_again(svc):
    odd = workbook([["Titel på risiko", "Org", "S", "K"], ["Brand", "IT", 1, 5]], title="Ark1")
    with pytest.raises(ValidationError, match="by hand"):
        svc.preview_sheet(odd)
    mapping = {"name": "Titel på risiko", "unit": "Org", "likelihood": "S", "consequence": "K"}
    svc.import_sheet(odd, "a.xlsx", mapping=mapping, mapping_name="Gammelt ark", confirm_scale=True)
    again = workbook([["Titel på risiko", "Org", "S", "K"], ["Brand", "IT", 2, 5]], title="Ark1")
    p = svc.preview_sheet(again, mapping_name="Gammelt ark")
    assert p["rows"][0]["action"] == "update"
    with pytest.raises(ValidationError, match="Unknown field"):
        svc.preview_sheet(odd, mapping={"colour_of_sky": "x"})


def test_rows_without_a_department_can_be_given_one_and_duplicates_are_flagged(svc):
    svc.create_risk(svc.hr.id, "Nedbrud af lønsystemet", method="iso27005",
                    method_inputs={"likelihood": 2, "consequence": 2})
    content = workbook([["Risiko", "Sandsynlighed", "Konsekvens"], ["Nedbrud af lønsystem", 3, 3]])
    p = svc.preview_sheet(content)
    assert p["rows"][0]["action"] == "error" and "no department" in p["rows"][0]["problems"][0]
    p = svc.preview_sheet(content, unit_id=svc.it.id)
    assert p["rows"][0]["action"] == "new"
    assert any("Possibly the same as 'Nedbrud af lønsystemet' in HR" in w for w in p["rows"][0]["warnings"])
    twice = workbook([["Risiko", "Afdeling", "Sandsynlighed", "Konsekvens"], ["X", "IT", 1, 1], ["x", "IT", 2, 2]])
    assert "The same risk as row 2" in svc.preview_sheet(twice)["rows"][1]["problems"][0]


def test_a_risk_with_control_adjustments_is_not_reassessed_from_a_sheet(svc):
    risk = svc.create_risk(svc.it.id, "Phishing", method="iso27005", method_inputs={"likelihood": 4, "consequence": 3})
    mfa = svc.create_control(svc.it.id, "MFA", risk_ids=[risk.id], frequency_reduction=0.5)
    svc.implement_control(mfa.id)
    assert svc.get_risk(risk.id).method_adjustments
    p = svc.preview_sheet(workbook([["Risiko", "Afdeling", "Sandsynlighed", "Konsekvens"], ["Phishing", "IT", 5, 3]]))
    assert p["rows"][0]["action"] == "error" and "control adjustments" in p["rows"][0]["problems"][0]


def test_the_template_goes_out_and_comes_back(svc):
    svc.import_sheet(first_sheet(svc), "v1.xlsx", confirm_scale=True)
    svc.create_risk(svc.hr.id, "Arbejdsmiljø", method="iso27005", method_inputs={"likelihood": 2, "consequence": 3})
    content = svc.assessment_template(svc.it.id)
    wb = load_workbook(io.BytesIO(content))
    assert wb.sheetnames == ["Guide", "Risks", "Lists"] and wb["Lists"].sheet_state == "hidden"
    ws = wb["Risks"]
    rows = list(ws.iter_rows(values_only=True))
    assert [r[1] for r in rows[1:]] == ["Nedbrud af lønsystem"]                 # only IT and below
    assert rows[1][2] == f"{svc.it.number} IT" and rows[1][6] == 3
    assert "chance a year" in wb["Guide"]["A8"].value
    ws.cell(2, 7, 5)
    ws.append([None, "Ny risiko fra IT", f"{svc.it.number} IT", "Anna Berg", None, None, 2, 2])
    buf = io.BytesIO()
    wb.save(buf)
    p = svc.preview_sheet(buf.getvalue())
    assert [r["action"] for r in p["rows"]] == ["update", "new"]
    out = svc.import_sheet(buf.getvalue(), "back.xlsx", confirm_scale=True)
    payroll = svc.get_risk(out["updated"][0])
    assert payroll.method_inputs["likelihood"] == 5 and payroll.sheet_source["from_score"]
    svc.update_risk(payroll.id, method_inputs={**payroll.method_inputs, "consequence": 3})
    assessed = svc.get_risk(payroll.id).sheet_source
    assert not assessed["from_score"] and assessed["assessed_on"]



def test_the_template_never_writes_a_formula(svc):
    """A risk's name is someone's text: in the sheet it stays text, and reads back exactly as it was."""
    svc.create_risk(svc.it.id, "=HYPERLINK(\"http://x\")", method="iso27005",
                    method_inputs={"likelihood": 2, "consequence": 3})
    wb = load_workbook(io.BytesIO(svc.assessment_template(svc.it.id)))
    cell = next(c for c in wb["Risks"]["B"] if str(c.value).startswith("=HYPERLINK"))
    assert cell.data_type == "s"

def test_the_workbook_and_a_backup_keep_where_a_risk_came_from(svc):
    svc.import_sheet(first_sheet(svc), "v1.xlsx", confirm_scale=True)
    before = {r.id: r.sheet_source for r in svc.list_risks()}
    content = svc.export_excel()
    report = svc.import_excel(content, replace=False)
    assert not report.get("updated") or all(x["type"] != "risk" for x in report["updated"])
    assert {r.id: r.sheet_source for r in svc.list_risks()} == before


def test_the_api(svc, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    odd = workbook([["Titel", "Org", "S", "K"], ["Brand", "IT", 1, 5], ["Tyveri", "IT", None, None]])
    cols = json.dumps({"name": "Titel", "unit": "Org", "likelihood": "S", "consequence": "K"})
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        p = c.post("/api/sheet-import/preview", params={"columns": cols}, content=odd).json()
        assert [r["action"] for r in p["rows"]] == ["new", "error"] and "_changes" not in p["rows"][0]
        r = c.post("/api/sheet-import", params={"columns": cols, "filename": "odd.xlsx", "mapping": "Odd"},
                   content=odd)
        assert r.status_code == 422 and "confirm the scale" in r.text
        r = c.post("/api/sheet-import", params={"columns": cols, "filename": "odd.xlsx", "mapping": "Odd",
                                               "confirm_scale": True}, content=odd)
        assert r.status_code == 200 and len(r.json()["created"]) == 1
        assert c.get("/api/sheet-import/mappings").json()[0]["name"] == "Odd"
        t = c.get("/api/sheet-import/template.xlsx", params={"business_unit_id": svc.it.id})
        assert t.status_code == 200 and load_workbook(io.BytesIO(t.content)).sheetnames[0] == "Guide"
        assert c.get("/api/sheet-import/drafts").json() == []
        risk = c.get("/api/risks").json()[0]
        assert risk["sheet_source"]["filename"] == "odd.xlsx"


def test_the_command_line(svc, tmp_path, capsys):
    import argparse

    from riskmesh.presentation.cli import run
    path = tmp_path / "register.xlsx"
    path.write_bytes(first_sheet(svc))

    def cmd(sheet_command, **kw):
        base = {"file": str(path), "sheet": None, "column": [], "mapping": None, "unit": None,
                "confirm_scale": False, "source": None}
        return run(argparse.Namespace(command="sheet", sheet_command=sheet_command, **{**base, **kw}), svc)
    assert cmd("preview") == 0
    out = capsys.readouterr().out
    assert "row 4    new" in out and "Unknown department 'Salg'" in out and "Likelihood 1:" in out
    assert cmd("import") == 1 and svc.list_risks() == []
    assert cmd("import", confirm_scale=True) == 0
    assert "Imported: 2 new" in capsys.readouterr().out
    assert cmd("drafts") == 0 and "Leverandør går konkurs" in capsys.readouterr().out
    out_file = tmp_path / "out.xlsx"
    assert run(argparse.Namespace(command="sheet", sheet_command="template", out=str(out_file), unit="IT"), svc) == 0
    assert out_file.exists()
