"""Control frameworks: your own catalogue (ISO 27001 in either edition, CIS, internal) and its coverage."""

import io
import json

import pytest
from openpyxl import Workbook, load_workbook

from riskmesh.domain import frameworks as fw
from riskmesh.domain import reference as ref
from riskmesh.domain.errors import NotFoundError, ValidationError
from riskmesh.domain.kri import iso_control
from riskmesh.domain.models import Control
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


def sheet(rows, header=("Kontrol-id", "Titel", "Tema")) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["Our catalogue of controls, 2026"])
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def store(svc, content, filename="catalogue.xlsx", name=None):
    shown = svc.preview_reference_data(content, filename, name)
    assert shown["can_be_stored"], shown["errors"]
    return svc.import_reference_data(content, filename, name, sha256=shown["sha256"])


@pytest.fixture()
def demo():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc


def test_references_are_compared_without_case_spaces_or_a_leading_a():
    assert fw.key("a 8.8") == fw.key("A.8.8") == fw.key("8.8") == "8.8"
    assert fw.key("A.12.6.1") == "12.6.1" and fw.key("PR.AA-01") == "PR.AA-01"
    # a reference to the 2013 edition or another framework is no longer cut to look like a 2022 one
    assert iso_control("ISO/IEC 27001:2022 A.5.17") == "A.5.17" and iso_control("8.8") == "A.8.8"
    assert iso_control("A.12.6.1") == "A.12.6.1" and iso_control("CIS  7.1") == "CIS 7.1"


def test_the_template_has_the_2022_numbers_and_no_titles(demo):
    wb = load_workbook(io.BytesIO(demo.framework_template()))
    rows = list(wb.active.iter_rows(values_only=True))
    assert rows[0] == ("Id", "Title", "Theme", "ISO 27001:2013", "Description")
    assert len(rows) == 94 and rows[1] == ("A.5.1", None, "Organisational", None, None)
    assert rows[-1] == ("A.8.34", None, "Technological", None, None)
    assert len(list(load_workbook(io.BytesIO(demo.framework_template(False))).active.iter_rows())) == 1


def test_a_sheet_becomes_a_catalogue_with_versions(demo):
    content = sheet([("A.12.6.1", "Our patching", "Operations"), ("A.9.4.2", "Our logins", "Access"),
                     (None, "a note without a number", None), ("a 12.6.1", "twice", None)])
    shown = demo.preview_reference_data(content, "ISO 2013.xlsx", "ISO/IEC 27001:2013")
    assert shown["type"] == ref.FRAMEWORK and shown["rows"] == 2 and not shown["errors"]
    assert "2 rows of the sheet were left out" in shown["warnings"][0]
    first = store(demo, content, "ISO 2013.xlsx", "ISO/IEC 27001:2013")
    assert first["number"] == 1 and first["filename"] == "ISO 2013.json"
    second = store(demo, sheet([("A.12.6.1", "Our patching, rewritten", "Operations")]), "v2.xlsx",
                   "ISO/IEC 27001:2013")
    assert second["number"] == 2 and second["changes"]["changed"]["count"] == 1
    assert [f["controls"] for f in demo.control_frameworks()] == [1]


def test_a_sheet_without_a_number_column_is_refused(demo):
    with pytest.raises(ValidationError, match="number"):
        demo.preview_reference_data(sheet([("x", "y")], ("Name", "Text")), "nothing.xlsx")


def test_the_json_is_checked():
    data = {"framework": {"name": "Ours"}, "controls": [{"id": "C-1"}, {"id": "c-1"}, {"id": "x" * 41}]}
    errors = ref.check(data).errors
    assert any("same reference" in e for e in errors) and any("longer than 40" in e for e in errors)
    assert ref.check({"framework": "Ours", "controls": []}).errors


def test_the_coverage(demo):
    with pytest.raises(NotFoundError, match="No control framework"):
        demo.framework_coverage()
    store(demo, demo.framework_template(), "iso.xlsx", "ISO/IEC 27001:2022")
    planned = demo.repo.list(Control)[0]
    demo.update_control(planned.id, implementation_status="PLANNED", iso_refs=["a 5.17", "CIS 4.1"])
    cov = demo.framework_coverage()
    assert cov["framework"]["name"] == "ISO/IEC 27001:2022" and cov["controls"] == 93
    rows = {r["id"]: r for r in cov["rows"]}
    assert rows["A.8.7"]["status"] == "covered" and rows["A.8.7"]["expected_loss"] > 0
    assert rows["A.8.8"]["open_findings"] == 1                     # a finding on Annex A 8.8 in the demo
    assert rows["A.5.17"]["status"] == "planned" and rows["A.5.17"]["controls"][0]["id"] == planned.id
    assert rows["A.5.1"]["status"] == "none" and rows["A.5.1"]["controls"] == []
    assert cov["covered"] + cov["partly"] + cov["planned"] + cov["none"] == 93
    assert {"reference": "CIS 4.1", "controls": [planned.name]} in cov["unknown_references"]
    assert [t["theme"] for t in cov["themes"]] == ["Organisational", "People", "Physical", "Technological"]
    with pytest.raises(NotFoundError, match="Stored: ISO/IEC 27001:2022"):
        demo.framework_coverage("CIS")


def test_two_frameworks_side_by_side(demo):
    store(demo, demo.framework_template(), "iso.xlsx", "ISO/IEC 27001:2022")
    store(demo, sheet([("CIS 4.1", "Secure configuration", "Basic")], ("Id", "Title", "Group")), "cis.csv.xlsx",
          "CIS Controls")
    control = next(c for c in demo.repo.list(Control) if c.implementation_status == "IMPLEMENTED")
    demo.update_control(control.id, iso_refs=[*control.iso_refs, "CIS 4.1"])
    cis = demo.framework_coverage("cis controls")
    assert cis["covered"] == 1 and cis["rows"][0]["title"] == "Secure configuration"
    assert not [u for u in demo.framework_coverage("ISO/IEC 27001:2022")["unknown_references"]
                if u["reference"].startswith("A.")]


def test_the_command_line(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation.cli import main
    monkeypatch.chdir(tmp_path)
    assert main(["demo"]) == 0
    assert main(["frameworks", "template", "iso.xlsx"]) == 0
    assert main(["frameworks", "template", "iso.xlsx"]) == 1                     # never over a file
    assert main(["frameworks", "import", "iso.xlsx", "--name", "ISO/IEC 27001:2022"]) == 0
    capsys.readouterr()
    assert main(["frameworks", "coverage"]) == 0
    out = capsys.readouterr().out
    assert "93 controls. Covered 3" in out and "A.8.7" in out and "A.5.1 " not in out
    (tmp_path / "x.json").write_text(json.dumps({"scenarios": [{"id": "S1", "title": "t"}]}), encoding="utf-8")
    assert main(["frameworks", "import", "x.json"]) == 1


def test_the_api(demo, monkeypatch):
    from fastapi.testclient import TestClient

    from riskmesh.presentation import api, host_check
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    client = TestClient(api.create_app(demo))
    assert client.get("/api/frameworks").json() == []
    template = client.get("/api/frameworks/template.xlsx")
    assert template.status_code == 200 and template.content[:2] == b"PK"
    store(demo, template.content, "iso.xlsx", "ISO/IEC 27001:2022")
    cov = client.get("/api/frameworks/coverage").json()
    assert cov["covered"] == 3
    assert client.get("/api/frameworks/coverage", params={"name": "nothing"}).status_code == 404


def test_the_2013_numbers_count_towards_the_2022_controls(demo):
    """An ISMS built on the 2013 edition, now on 2022: old references still count."""
    catalogue = sheet([("A.8.8", "Our vulnerability management", "Technological", "A.12.6.1, A.18.2.3"),
                       ("A.5.15", "Our access control", "Organisational", "A.9.1.1; A.9.1.2"),
                       ("A.5.1", "Our policies", "Organisational", "A.5.1.1, A.5.1.2")],
                      ("Id", "Title", "Theme", "ISO 27001:2013"))
    shown = demo.preview_reference_data(catalogue, "iso.xlsx", "ISO/IEC 27001:2022")
    assert any("6 equivalents" in n for n in shown["notes"])
    store(demo, catalogue, "iso.xlsx", "ISO/IEC 27001:2022")
    store(demo, sheet([("A.12.6.1", "Old patching", "A.12"), ("A.9.1.1", "Old access policy", "A.9")]),
          "iso2013.xlsx", "ISO/IEC 27001:2013")
    implemented = [c for c in demo.repo.list(Control) if c.implementation_status == "IMPLEMENTED"]
    demo.update_control(implemented[0].id, iso_refs=["A.12.6.1"])          # only the old number
    demo.update_control(implemented[1].id, iso_refs=["A.9.1.1", "A.5.15"])  # both
    cov = demo.framework_coverage("ISO/IEC 27001:2022")
    rows = {r["id"]: r for r in cov["rows"]}
    assert rows["A.8.8"]["status"] == "covered" and rows["A.8.8"]["equivalents"] == ["A.12.6.1", "A.18.2.3"]
    assert {"id": implemented[0].id, "name": implemented[0].name, "status": "IMPLEMENTED",
            "references": ["A.12.6.1"]} in rows["A.8.8"]["controls"]
    assert rows["A.5.15"]["controls"] == [{"id": implemented[1].id, "name": implemented[1].name,
                                           "status": "IMPLEMENTED", "references": ["A.5.15", "A.9.1.1"]}]
    assert rows["A.5.1"]["status"] == "none"
    # the 2013 numbers are in a stored catalogue, so they are not listed as unknown
    assert not [u for u in cov["unknown_references"] if u["reference"] in ("A.12.6.1", "A.9.1.1")]
    old = demo.framework_coverage("ISO/IEC 27001:2013")
    assert old["covered"] == 2


def test_one_control_meets_several_frameworks_and_bare_numbers_are_warned_about(demo):
    store(demo, demo.framework_template(), "iso.xlsx", "ISO/IEC 27001:2022")
    store(demo, sheet([("CIS 7.1", "Vulnerability management process", "Basic")]), "cis.xlsx", "CIS Controls v8")
    store(demo, sheet([("GDPR Art. 32", "Security of processing", "Security")]), "gdpr.xlsx", "GDPR")
    control = next(c for c in demo.repo.list(Control) if c.implementation_status == "IMPLEMENTED")
    demo.update_control(control.id, iso_refs=["A.8.8", "CIS 7.1", "GDPR Art. 32"])
    for name, row_id in (("ISO/IEC 27001:2022", "A.8.8"), ("CIS Controls v8", "CIS 7.1"), ("GDPR", "GDPR Art. 32")):
        cov = demo.framework_coverage(name)
        row = next(r for r in cov["rows"] if r["id"] == row_id)
        assert row["status"] == "covered" and control.id in [c["id"] for c in row["controls"]]
        assert not cov["unknown_references"]
    shown = demo.preview_reference_data(sheet([("7.1", "Bare", "Basic")]), "cis-bare.xlsx", "CIS bare")
    assert any("prefix, such as CIS 7.1" in w for w in shown["warnings"])


def invented_scf() -> bytes:
    """The shape of the full Secure Controls Framework (scf-full-*.json), with invented controls."""
    return json.dumps({
        "metadata": {"source": "Secure Controls Framework (SCF)", "version": "2099.1"},
        "controls": [
            {"scf_id": "XYZ-01", "scf_domain": "Invented domain", "scf_control_name": "Invented patching",
             "description": "An invented description.",
             "mappings": [{"framework": "ISO 27002 2022", "ids": ["3.1", "8.8"]},
                          {"framework": "EMEA EU GDPR 2016", "ids": ["Article 32.1(b)"]},
                          {"framework": "CIS CSC 8.1", "ids": ["7.1"]},
                          {"framework": "Some other law", "ids": ["§ 4"]}]},
            {"scf_id": "XYZ-02", "scf_domain": "Invented domain", "scf_control_name": "Invented logging",
             "mappings": [{"framework": "NIST CSF 2.0", "ids": ["DE.CM-01"]}]}]}).encode()


def test_the_full_scf_becomes_a_catalogue_with_the_chosen_frameworks(demo):
    shown = demo.preview_reference_data(invented_scf(), "scf-full-2099.1.json")
    assert shown["type"] == ref.FRAMEWORK and shown["name"] == "SCF 2099.1" and shown["rows"] == 2
    assert not shown["errors"] and any("Equivalents from" in n for n in shown["notes"])
    store(demo, invented_scf(), "scf-full-2099.1.json")
    stored = json.loads(demo.import_file_content(demo.control_frameworks()[0]["id"])[1])
    first = stored["controls"][0]
    assert first["title"] == "Invented patching" and first["theme"] == "Invented domain"
    # Annex A only (not ISO 27002's clause 3.1), with prefixes, and the whole GDPR point next to its letter
    assert first["equivalents"] == ["A.8.8", "GDPR Article 32.1(b)", "GDPR Article 32.1", "CIS 7.1"]
    control = next(c for c in demo.repo.list(Control) if c.implementation_status == "IMPLEMENTED")
    demo.update_control(control.id, iso_refs=["8.8", "GDPR Art. 32.1"])
    row = demo.framework_coverage("SCF 2099.1")["rows"][0]
    assert row["status"] == "covered" and row["controls"][0]["references"] == ["A.8.8", "GDPR Art. 32.1"]


def test_the_scf_frameworks_can_be_chosen(demo):
    shown = demo.preview_reference_data(invented_scf(), "scf.json", "SCF", mappings={"Some other law": "LAW "})
    assert shown["rows"] == 2
    demo.import_reference_data(invented_scf(), "scf.json", "SCF", sha256=shown["sha256"],
                               mappings={"Some other law": "LAW "})
    stored = json.loads(demo.import_file_content(demo.control_frameworks()[0]["id"])[1])
    assert stored["controls"][0]["equivalents"] == ["LAW § 4"] and "equivalents" not in stored["controls"][1]
    assert fw.scf_frameworks(json.loads(invented_scf()))[0] == ("CIS CSC 8.1", 1)


def test_an_oscal_catalogue(demo):
    oscal = {"catalog": {"uuid": "00000000-0000-4000-8000-000000000000",
                         "metadata": {"title": "Invented catalogue", "version": "1.0"},
                         "groups": [{"id": "ac", "title": "Access", "controls": [
                             {"id": "ac-1", "title": "Policy", "props": [{"name": "label", "value": "AC-1"}],
                              "parts": [{"name": "statement", "prose": "Have a policy."}],
                              "controls": [{"id": "ac-1.1", "title": "Review it"}]}]}]}}
    content = json.dumps(oscal).encode()
    shown = demo.preview_reference_data(content, "catalog.json")
    assert shown["type"] == ref.FRAMEWORK and shown["name"] == "Invented catalogue" and shown["rows"] == 2
    store(demo, content, "catalog.json")
    stored = json.loads(demo.import_file_content(demo.control_frameworks()[0]["id"])[1])
    assert stored["controls"] == [{"id": "AC-1", "title": "Policy", "theme": "Access", "description": "Have a policy."},
                                  {"id": "ac-1.1", "title": "Review it", "theme": "Access"}]


def test_articles_are_the_same_however_they_are_written():
    assert fw.key("GDPR Art. 32") == fw.key("GDPR Article 32") == fw.key("gdpr art 32") == "GDPRART32"
    assert fw.key("Party 1") == "PARTY1"
