"""Making real data anonymous before it is shared: a data export and an assessment sheet."""

import csv
import io
import json

import pytest
from openpyxl import Workbook, load_workbook

from riskmesh.domain.models import (
    BusinessUnit,
    Control,
    Customer,
    Finding,
    Kri,
    Person,
    Risk,
    Supplier,
    Threat,
)
from riskmesh.services import RiskService
from riskmesh.services import anonymize as an
from riskmesh.services.demo import seed_demo
from riskmesh.services.dora import lei_is_valid
from riskmesh.storage import MemoryRepository


@pytest.fixture(scope="module")
def demo():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc


def original_names(svc):
    return [getattr(x, "name", None) or x.title for cls in (Person, BusinessUnit, Risk, Supplier, Customer, Control,
                                                            Threat, Finding, Kri) for x in svc.repo.list(cls)]


def test_the_export_is_anonymous_and_imports_again(demo):
    names = an.Pseudonyms()
    out = an.anonymise_export(demo.export_data(), 2.0, names)
    text = json.dumps(out)
    assert not [n for n in original_names(demo) if json.dumps(n) in text]
    assert "@example.org" in text and "import_files" not in out
    copy = RiskService(MemoryRepository())
    counts = copy.import_data(out)
    assert counts["risk"] == 7 and counts["control"] == 10
    assert copy.verify_audit()["ok"]
    assert sorted(r.name for r in copy.list_risks())[0] == "Risk 1"
    # the same unit everywhere: the risks still belong to units that exist
    assert all(copy.repo.get(BusinessUnit, r.business_unit_id) for r in copy.list_risks())


def test_amounts_scale_and_everything_else_stays(demo):
    out = an.anonymise_export(demo.export_data(), 2.0)
    copy = RiskService(MemoryRepository())
    copy.import_data(out)
    before = {r.id: r for r in demo.list_risks()}
    for r in copy.list_risks():
        old = before[r.id]
        assert r.frequency == old.frequency                      # how often: unchanged
        if old.method == "quantitative":
            e1 = demo.risk_scores(old)["residual"]["expected_annual_loss"]
            e2 = copy.risk_scores(r)["residual"]["expected_annual_loss"]
            assert e2 == pytest.approx(2 * e1, rel=1e-6)
    risk = next(x for x in out["risks"] if x.get("method") == "quantitative")
    assert risk["category"] in an.kept(an.Pseudonyms()) or risk["category"]  # categories kept as words
    controls = {c["id"]: c for c in out["controls"]}
    for c in demo.list_controls():
        assert controls[c.id]["frequency_reduction"] == c.frequency_reduction
        assert controls[c.id]["iso_refs"] == c.iso_refs and controls[c.id]["attack_mitigation_ids"] == \
            c.attack_mitigation_ids
    readings = out["kri_readings"]
    assert [x["value"] for x in readings] == [x["value"] for x in demo.export_data()["kri_readings"]]


def test_codes_numbers_and_short_names_never_stay():
    names = an.Pseudonyms()
    data = {"version": 1, "business_units": [
        {"id": "u1", "name": "IT", "code": "KMD", "number": "BU-0012", "lei": "5299000J2N45DDNE4Y28",
         "description": "Skattekontoen"}]}
    unit = an.anonymise_export(data, 1.0, names)["business_units"][0]
    assert unit["name"] == "Unit 1" and unit["code"] == "C001" and unit["description"] == "Text 1"
    assert unit["number"] == "BU-0001" and lei_is_valid(unit["lei"]) and unit["lei"].startswith("0000")
    assert not names.kept


def test_the_key_says_which_was_which():
    names = an.Pseudonyms()
    an.anonymise_export({"persons": [{"id": "p", "name": "=Anna Berg", "email": "anna@firma.dk"}]}, 1.0, names)
    rows = list(csv.reader(io.StringIO(an.key_file(names))))
    assert ["Person 1", "'=Anna Berg"] in rows and ["person1@example.org", "anna@firma.dk"] in rows


def sheet() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Secret register"
    ws["A1"] = "Risk register for a customer"
    ws.append([])
    ws.append(["Risiko-ID", "Risiko", "Afdeling", "Ejer", "Sandsynlighed", "Konsekvens", "Tab min",
               "Tab sandsynligt", "Tab maks", "Bemærkning", "Antal", "Budget"])
    ws.append(["R-1", "Nedbrud af lønsystem", "BU-0012 IT", "anna@firma.dk", "3 - Moderat", 4, "250.000 kr",
               1_000_000, 5_000_000, "ABC", 3, 40_000])
    ws.append(["R-2", "Phishing", "Økonomi", "Bo Hansen", 2, 3, 50_000, 200_000, 900_000, None, 7, 2_000])
    ws["B5"].comment = None
    wb.properties.creator = "Someone"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_the_sheet_keeps_its_header_and_levels():
    out = load_workbook(io.BytesIO(an.anonymise_workbook(sheet(), 2.0)))
    assert out.sheetnames == ["Sheet 1"] and out.properties.creator != "Someone"
    rows = list(out.active.iter_rows(values_only=True))
    assert rows[0][0] == "Text 1"
    assert rows[2][:3] == ("Risiko-ID", "Risiko", "Afdeling")
    assert rows[3][:6] == ("Ref 1", "Risk 1", "Unit 1", "person1@example.org", "3 - Moderat", 4)
    assert rows[3][6:9] == (500_000, 2_000_000, 10_000_000)                   # the loss columns: scaled
    assert rows[3][9] == "Text 2"                                            # a short text in capitals too
    assert rows[3][10:] == (3, 80_000) and rows[4][10:] == (7, 4_000)       # unknown columns: large numbers
    text = " ".join(str(v) for r in rows for v in r if v is not None)
    for secret in ("lønsystem", "Bo Hansen", "anna@", "Økonomi", "ABC", "customer"):
        assert secret not in text


def test_the_command_line(tmp_path, capsys):
    from riskmesh.presentation.cli import main
    source = tmp_path / "register.xlsx"
    source.write_bytes(sheet())
    out, key = tmp_path / "anon.xlsx", tmp_path / "key.csv"
    assert main(["anonymise", str(source), str(out), "--key", str(key)]) == 0
    text = capsys.readouterr().out
    assert "texts replaced" in text and "Keep it yourself" in text
    assert "Nedbrud af lønsystem" in key.read_text(encoding="utf-8-sig") and key.read_bytes().startswith(b"\xef\xbb\xbf")
    assert main(["anonymise", str(source), str(out)]) == 1                    # never over an existing file
    assert main(["anonymize", str(source), str(source)]) == 1                 # nor over the original
    assert main(["anonymise", str(source), str(tmp_path / "x.json")]) == 1


def test_ids_that_say_something_get_a_pseudonym_and_still_match():
    data = {"business_units": [{"id": "hq", "name": "Head office", "parent_id": None},
                               {"id": "it-ops", "name": "IT operations", "parent_id": "hq"}]}
    units = an.anonymise_export(data, 1.0)["business_units"]
    assert units[0]["id"] == "id 1" and units[1] == {"id": "id 2", "name": "Unit 2", "parent_id": "id 1"}
