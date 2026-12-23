"""Suppliers' assurance reports read from PDF (invented reports; the PDFs are made by tests/pdf_maker.py)."""
import json

import pytest

from riskmesh.domain import assurance as asr
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

pytest.importorskip("pdfplumber")
from pdf_maker import make_pdf

W = (40, 150, 150, 150)


def soc2() -> bytes:
    return make_pdf([
        ["SOC 2 Type II Report on Cloud Hosting by Northwind Cloud", "Independent Service Auditor's Report",
         "for the period January 1, 2025 to December 31, 2025",
         "In our opinion, in all material respects, except for the matter described,",
         "Basis for qualified opinion", "Signed: Example Audit (not a real firm) with KPMG", "The carve-out method was used.",
         "The report covers the trust services criteria relevant to security and availability."],
        ["Control objective 1: Logical access is restricted",
         ("table", [["No.", "Control activity", "Tests performed", "Results of tests"],
                    ["CC6.1", "Access is approved", "Inspected a sample of 25 requests", "No exceptions noted."],
                    ["CC6.2", "Leavers are removed", "Inspected a sample of 40 leavers",
                     "2 of 40 leavers kept access."]], W)],
        [("table", [["CC6.3", "Reviews of access", "Inspected 4 quarterly reviews", "One review was late."]], W),
         "Complementary User Entity Controls", "User entities are responsible for:",
         "1. Approving the access of their own users", "and removing it when they leave.",
         "2. Reviewing the reports they receive.", "Section V Other Information"],
    ])


def isae_da() -> bytes:
    return make_pdf([
        ["ISAE 3402 type 2-erklæring om generelle it-kontroller", "Uafhængig revisors erklæring",
         "i perioden fra 1. januar 2025 til 31. december 2025",
         "Det er vores opfattelse, at kontrollerne i alle væsentlige henseender har fungeret effektivt.",
         "Underleverandører er udeladt efter den partielle metode. Beierholm"],
        ["Kontrolmål A: Adgang til systemer er begrænset",
         ("table", [["Nr.", "Kontrolaktivitet", "Revisors test", "Resultat af test"],
                    ["A.5.15", "Adgang godkendes", "Stikprøve på 20 tildelinger", "Ingen afvigelser konstateret."],
                    ["A.8.8", "Sårbarheder rettes", "Stikprøve på 10 patches", "1 ud af 10 patches var forsinket."]],
          W)],
    ])


@pytest.fixture
def svc():
    s = RiskService(MemoryRepository())
    unit = s.create_business_unit("IT")
    s.create_supplier("Northwind Cloud", tier="CRITICAL")
    s.create_supplier("Contoso Data", tier="IMPORTANT")
    s.create_service(unit.id, "Hosting")
    s.create_control(unit.id, "Joiner-mover-leaver", control_type="PREVENTIVE")
    return s


def test_a_soc_2_report_is_read_into_a_draft():
    d = asr.extract(soc2(), "soc2.pdf")
    assert (d["standard"], d["type"], d["period_start"], d["period_end"]) == ("SOC 2", "2", "2025-01-01", "2025-12-31")
    assert (d["opinion"], d["auditor"], d["subservice_method"]) == ("qualified", "KPMG", "carve-out")
    assert d["criteria"] == ["security", "availability"]
    tested = {c["reference"]: c for c in d["controls"]}
    assert (tested["CC6.1"]["deviations"], tested["CC6.1"]["sample"]) == (0, 25)
    assert (tested["CC6.2"]["deviations"], tested["CC6.2"]["sample"]) == (2, 40)
    assert tested["CC6.3"]["deviations"] is None and not tested["CC6.3"]["sure"] and tested["CC6.3"]["page"] == 3
    assert tested["CC6.3"]["objective"].startswith("Control objective 1")      # the table continued on page 3
    assert [c["text"] for c in d["cuecs"]] == ["Approving the access of their own users and removing it when "
                                               "they leave.", "Reviewing the reports they receive."]
    assert d["found"]["period_end"] == {"page": 1, "sure": True} and d["supplier"] is None


def test_a_danish_isae_3402_report_is_read():
    d = asr.extract(isae_da(), "isae.pdf")
    assert (d["standard"], d["type"], d["period_end"], d["opinion"]) == ("ISAE 3402", "2", "2025-12-31", "unqualified")
    assert (d["auditor"], d["subservice_method"]) == ("Beierholm", "carve-out")
    assert [(c["reference"], c["deviations"], c["sample"]) for c in d["controls"]] == [("A.5.15", 0, 20),
                                                                                       ("A.8.8", 1, 10)]
    assert any("CUEC" in n for n in d["notes"])


@pytest.mark.parametrize("result, expected", [
    ("No exceptions noted.", (0, 25, "none")),
    ("No exceptions or deviations were noted.", (0, 25, "none")),
    ("No exceptions noted (0 of 25).", (0, 25, "none")),
    ("Ingen afvigelser konstateret.", (0, 25, "none")),
    ("Ingen væsentlige afvigelser.", (0, 25, "none")),
    ("No exceptions noted, except for 2 of 25 requests.", (2, 25, "deviation")),
    ("Except for 2 of 30 requests, no exceptions noted.", (2, 30, "deviation")),
    ("Ingen afvigelser, bortset fra 2 ud af 30 anmodninger.", (2, 30, "deviation")),
    ("No deviations noted; however, one was late.", (None, 25, "unknown")),
    ("No deviations noted in 23 of 25 requests; however, two were late.", (None, 25, "unknown")),
    ("No exceptions noted, except for 1 of 10 joiners and 2 of 15 leavers.", (None, 25, "unknown")),
    ("No exceptions noted in May. One deviation in June.", (None, 25, "unknown")),
    ("No exceptions noted for access. 2 of 25 requests were late.", (None, 25, "unknown")),
    ("Ingen afvigelser, dog var en forsinket.", (None, 25, "unknown")),
    ("Ingen bemærkninger, men en gennemgang manglede.", (None, 25, "unknown")),
    ("2 of 40 leavers kept access.", (2, 40, "deviation")),
    ("One review was late.", (None, 25, "unknown")),
])
def test_a_clean_phrase_does_not_hide_the_reservation_beside_it(result, expected):
    assert asr.deviations_of(result, "Inspected a sample of 25 requests") == expected


def test_a_reservation_in_a_tested_control_reaches_the_draft():
    d = asr.extract(make_pdf([[("table", [
        ["No.", "Control activity", "Tests performed", "Results of tests"],
        ["A1", "Access is approved", "Inspected requests", "No exceptions, except 2 of 25."],
        ["A2", "Adgang fjernes", "Inspected leavers", "Ingen afvigelser, dog en forsinket."]], W)]]))
    assert [(c["deviations"], c["sample"], c["sure"]) for c in d["controls"]] == [(2, 25, True), (None, None, False)]
    assert any("1 tested controls" in n for n in d["notes"])


@pytest.mark.parametrize("lines, opinion, sure", [
    (["We have issued an unqualified opinion."], "unqualified", True),
    (["Unqualified opinion", "In our opinion, the controls operated effectively."], "unqualified", True),
    (["In our opinion, the controls operated effectively.", "Test 4: no exceptions except for the one late request."],
     "unqualified", True),
    (["Det er vores opfattelse, at kontrollerne har fungeret effektivt.",
      "Test 4: ingen afvigelser bortset fra en forsinket anmodning."], "unqualified", True),
    (["Konklusion uden forbehold"], "unqualified", True),
    (["Basis for qualified opinion", "In our opinion, the controls operated effectively."], "qualified", False),
    (["In our opinion, except for the matter described above, the controls", "operated effectively."],
     "qualified", False),
    (["Except for the matter described above, in our opinion the controls operated effectively."],
     "qualified", False),
    (["Efter vores opfattelse har kontrollerne i perioden fra 1. januar 2025", "til 31. december 2025, bortset fra "
      "det beskrevne forhold, fungeret effektivt."], "qualified", False),
    (["Konklusion med forbehold", "Det er vores opfattelse, at kontrollerne har fungeret."], "qualified", False),
])
def test_the_opinion_is_qualified_only_by_its_own_words(lines, opinion, sure):
    d = asr.extract(make_pdf([lines]))
    assert (d["opinion"], d["found"]["opinion"]["sure"]) == (opinion, sure)


@pytest.mark.parametrize("lines, opinion, noted", [
    (["In our opinion, the controls operated effectively.",
      "Section V was not examined and, accordingly, we do not express an opinion on it."], "unqualified", True),
    (["Det er vores opfattelse, at kontrollerne har fungeret effektivt.",
      "Afsnit 5 er ikke omfattet, og vi udtrykker derfor ingen konklusion herom."], "unqualified", True),
    (["Basis for qualified opinion", "In our opinion, the controls operated effectively.",
      "We do not express an opinion on Section V.", "We do not express an opinion on Section VI."], "qualified", False),
    (["Disclaimer of opinion", "We do not express an opinion on the controls."], "disclaimer", False),
    (["Accordingly, we do not express an opinion."], "disclaimer", False),
    (["Disclaimer of opinion", "In our opinion, the evidence was not sufficient."], "disclaimer", False),
    (["Grundlag for manglende konklusion", "Vi afstår fra at udtrykke en konklusion."], "disclaimer", False),
    (["Vi udtrykker ingen konklusion om kontrollerne."], "disclaimer", False),
])
def test_a_part_that_was_not_examined_is_not_a_disclaimer(lines, opinion, noted):
    d = asr.extract(make_pdf([lines]))
    assert d["opinion"] == opinion
    assert any("expresses none on something (page 1)" in n for n in d["notes"]) == noted
    if opinion != "disclaimer":
        assert not d["found"]["opinion"]["sure"]


def test_what_is_not_a_readable_pdf_is_refused(svc):
    with pytest.raises(ValidationError, match="not a PDF"):
        svc.extract_assurance_report(b"hello", "x.pdf")
    blank = make_pdf([[]])
    with pytest.raises(ValidationError, match="no text"):
        svc.extract_assurance_report(blank, "scan.pdf")


def reviewed(svc, pdf=None):
    d = svc.extract_assurance_report(pdf or soc2(), "soc2.pdf")
    d["services"] = ["Hosting"]
    d["subservice_organisations"] = ["Contoso Data", "Fabrikam Power"]
    d["controls"][2]["deviations"], d["controls"][2]["sample"] = 1, 4
    d["cuecs"][0]["controls"] = ["Joiner-mover-leaver"]
    return d


def test_the_draft_names_the_supplier_and_the_review_is_checked_before_it_is_stored(svc):
    d = svc.extract_assurance_report(soc2(), "soc2.pdf")
    assert d["supplier"] == "Northwind Cloud"         # named in the title
    d["supplier"] = "Nobody Ltd"
    d["cuecs"][0]["controls"] = ["No such control"]
    p = svc.preview_assurance_report(json.dumps(d))
    assert not p["can_be_stored"] and any("Nobody Ltd" in e for e in p["errors"])
    assert any("No such control" in e for e in p["errors"])
    with pytest.raises(ValidationError, match="has errors"):
        svc.import_assurance_report(json.dumps(d))


def test_a_reviewed_report_is_stored_with_its_pdf_and_its_deviations_become_findings(svc):
    pdf = soc2()
    text = json.dumps(reviewed(svc, pdf))
    p = svc.preview_assurance_report(text)
    assert p["can_be_stored"] and (p["tested"], p["with_deviations"]) == (3, 2)
    assert p["deviation_rate"] == pytest.approx(3 / 69)
    assert any("Fabrikam Power" in w for w in p["warnings"]) and any("1 of 2 CUECs" in w for w in p["warnings"])
    with pytest.raises(ConflictError):
        svc.import_assurance_report(text, sha256="0" * 64)
    with pytest.raises(ValidationError, match="not the one the draft was read from"):
        svc.import_assurance_report(text, isae_da(), "other.pdf")
    r = svc.import_assurance_report(text, pdf, "soc2.pdf", sha256=p["sha256"])
    assert (r.standard, r.report_type, r.opinion) == ("SOC 2", "2", "qualified")
    assert [svc.get_supplier(i).name for i in r.subservice_supplier_ids] == ["Contoso Data"]
    assert r.subservice_organisations == ["Fabrikam Power"] and r.import_file_id
    found = {f.reference: f for f in svc.list_findings()}
    assert set(found) == {"CC6.2", "CC6.3"} and found["CC6.2"].source_type == "ISAE3402"
    assert (found["CC6.2"].report_year, svc.get_supplier(found["CC6.2"].supplier_id).name) == (2025, "Northwind Cloud")
    # the same report again replaces it, and does not duplicate the findings
    again = svc.import_assurance_report(text, pdf, "soc2.pdf")
    assert again.id == r.id and len(svc.list_assurance_reports()) == 1 and len(svc.list_findings()) == 2


def test_the_overview_says_what_a_review_would_ask(svc):
    svc.import_assurance_report(json.dumps(reviewed(svc)))
    o = svc.assurance_overview(today="2026-06-30")
    row = o["reports"][0]
    issues = " | ".join(row["issues"])
    assert "no bridge letter" in issues and "qualified opinion" in issues
    assert "2 deviations without the supplier's response" in issues and "1 CUECs with none" in issues
    assert "Fabrikam Power" in issues
    assert [s["name"] for s in o["suppliers_without_current_report"]] == ["Contoso Data"]
    svc.update_assurance_report(row["id"], bridge_letter_until="2026-06-30")
    issues = " | ".join(svc.assurance_overview(today="2026-06-30")["reports"][0]["issues"])
    assert "bridge letter" not in issues
    assert "out of date" in " | ".join(svc.assurance_overview(today="2027-08-01")["reports"][0]["issues"])


def test_the_window_lists_the_reports_and_imports_a_reviewed_draft(svc, tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    from riskmesh.gui import dialogs
    draft = tmp_path / "soc2.json"
    draft.write_text(json.dumps(reviewed(svc)), encoding="utf-8")
    names = iter([(str(draft), ""), ("", "")])          # the draft, then no PDF
    monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *a, **k: next(names))
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *a, **k: QtWidgets.QMessageBox.Yes)
    d = dialogs.AssuranceReportsDialog(svc)
    assert d.table.rowCount() == 0 and "Contoso Data" in d.detail.toPlainText()
    d.import_draft()
    assert d.table.rowCount() == 1 and len(svc.list_findings()) == 2
    d.table.selectRow(0)
    assert "qualified" in d.detail.toPlainText() and "Joiner-mover-leaver" in d.detail.toPlainText()
    d.close()


def test_the_api_reads_previews_and_stores_a_report(svc):
    import base64

    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    pdf = soc2()
    with TestClient(create_app(svc, Settings(backend="memory", api_key=None))) as c:
        draft = c.post("/api/assurance-reports/extract?filename=soc2.pdf", content=pdf).json()
        assert draft["standard"] == "SOC 2" and draft["supplier"] == "Northwind Cloud"
        draft["controls"][2]["deviations"], draft["controls"][2]["sample"] = 0, 4
        shown = c.post("/api/assurance-reports/preview", content=json.dumps(draft)).json()
        assert shown["can_be_stored"] and shown["with_deviations"] == 1
        body = json.dumps({"draft": draft, "pdf_b64": base64.b64encode(pdf).decode()})
        assert c.post("/api/assurance-reports/import", content=body).status_code == 422     # not previewed
        sha = c.post("/api/assurance-reports/preview",
                     content=json.dumps(draft, sort_keys=True)).json()["sha256"]
        stored = c.post(f"/api/assurance-reports/import?sha256={sha}", content=body)
        assert stored.status_code == 201, stored.text
        rid = stored.json()["id"]
        assert c.patch(f"/api/assurance-reports/{rid}", content=json.dumps({"status": "issued"})).json()["status"] == "issued"
        overview = c.get("/api/assurance-reports/overview").json()
        assert overview["reports"][0]["with_deviations"] == 1
        assert c.delete(f"/api/assurance-reports/{rid}").status_code == 204
        assert c.get("/api/assurance-reports").json() == []


def test_an_anonymised_export_keeps_no_text_of_a_report(svc):
    from riskmesh.services import anonymize
    svc.import_assurance_report(json.dumps(reviewed(svc)))
    out = anonymize.anonymise_export(svc.export_data(), 1.7)
    text = json.dumps(out["assurance_reports"]) + json.dumps(out["findings"])
    for original in ("Northwind", "Leavers are removed", "Approving the access", "KPMG", "Fabrikam", "kept access"):
        assert original not in text
    report = out["assurance_reports"][0]
    assert (report["standard"], report["report_type"], report["opinion"]) == ("SOC 2", "2", "qualified")
    assert report["controls"][1]["deviations"] == 2 and report["import_file_id"] is None


def test_the_command_line_reads_checks_and_imports(svc, tmp_path, capsys, monkeypatch):
    from riskmesh.presentation import cli
    monkeypatch.setattr(cli, "make_service", lambda *a, **k: svc, raising=False)
    pdf, draft = tmp_path / "soc2.pdf", tmp_path / "soc2.json"
    pdf.write_bytes(soc2())
    assert cli.main(["assurance", "extract", str(pdf), str(draft)]) == 0
    out = capsys.readouterr().out
    assert "SOC 2 type 2, 2025-01-01 to 2025-12-31, opinion qualified" in out and "To check:" in out
    d = json.loads(draft.read_text(encoding="utf-8"))
    d["cuecs"][0]["controls"] = ["No such control"]
    draft.write_text(json.dumps(d), encoding="utf-8")
    assert cli.main(["assurance", "import", str(draft), "--pdf", str(pdf)]) == 1
    assert "No such control" in capsys.readouterr().err and svc.list_assurance_reports() == []
    d["cuecs"][0]["controls"] = ["Joiner-mover-leaver"]
    draft.write_text(json.dumps(d), encoding="utf-8")
    assert cli.main(["assurance", "import", str(draft), "--pdf", str(pdf), "--check"]) == 0
    assert svc.list_assurance_reports() == []
    assert cli.main(["assurance", "import", str(draft), "--pdf", str(pdf)]) == 0
    assert "The PDF is archived" in capsys.readouterr().out
    assert cli.main(["assurance", "list"]) == 0
    out = capsys.readouterr().out
    assert "Northwind Cloud:" in out and "No current report: Contoso Data" in out
