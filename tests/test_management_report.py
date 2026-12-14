"""The report for management and the board: its figures, and the Word and PowerPoint files."""

import io
import posixpath
import zipfile
from xml.etree import ElementTree

import pytest

from riskmesh.domain import ooxml
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


@pytest.fixture(scope="module")
def demo():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc


def parts(content: bytes):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        return {name: z.read(name).decode("utf-8") for name in z.namelist()}


def check_package(content: bytes, main: str):
    """Well-formed XML, content types for every part, and relationships that point at parts in the file."""
    files = parts(content)
    assert main in files
    for text in files.values():
        ElementTree.fromstring(text.encode("utf-8"))     # raises on XML that is not well-formed
    types = ElementTree.fromstring(files["[Content_Types].xml"].encode())
    ns = "{http://schemas.openxmlformats.org/package/2006/content-types}"
    overrides = {o.get("PartName") for o in types.iter(f"{ns}Override")}
    defaults = {d.get("Extension") for d in types.iter(f"{ns}Default")}
    for name in files:
        if name != "[Content_Types].xml":
            assert "/" + name in overrides or name.rsplit(".", 1)[-1] in defaults, name
    for name, text in files.items():
        if not name.endswith(".rels"):
            continue
        base = posixpath.dirname(posixpath.dirname(name))
        for rel in ElementTree.fromstring(text.encode()):
            target = posixpath.normpath(posixpath.join(base, rel.get("Target")))
            assert target in files, (name, target)
    return files


def test_the_figures_are_those_of_the_reports(demo):
    d = demo.management_report()
    engine, _, vary = demo.engine_for("reports")
    report = demo.simulation_report(50_000, 42, engine=engine, vary_drivers=vary)
    assert d["total"]["mean"] == pytest.approx(report["total"]["mean"])
    assert d["risk_count"] == len(report["risks"]) == 7
    assert d["reduction"] == pytest.approx(d["inherent"]["mean"] - d["total"]["mean"])
    assert [r["mean"] for r in d["top_risks"]] == sorted((r["mean"] for r in d["top_risks"]), reverse=True)
    assert d["scope"]["name"] == "the whole organisation" and d["fingerprint"]
    text = " ".join(d["summary"])
    assert "We expect to lose" in text and "Outside appetite: IT risk tolerance" in text
    assert "most worth doing next" in text
    assert all(c["status"] != "IMPLEMENTED" for c in d["controls"])
    assert d["conditions"]["fit_for"]


def test_danish_and_one_unit(demo):
    it = next(u for u in demo.list_business_units() if u.name == "IT")
    d = demo.management_report(it.id, "da")
    assert d["scope"]["name"] == "IT" and d["risk_count"] == 3
    assert d["summary"][0].startswith("Vi forventer at tabe") and " DKK" in d["summary"][0]
    assert "." in d["summary"][0].split("tabe ")[1].split(" DKK")[0]       # 383.141: Danish thousands
    with pytest.raises(ValidationError):
        demo.management_report(language="xx")


def test_no_risks():
    with pytest.raises(ValidationError):
        RiskService(MemoryRepository()).management_report()


def test_word_file(demo):
    files = check_package(demo.management_report_docx(language="da"), "word/document.xml")
    body = files["word/document.xml"]
    for text in ("Risikorapport for hele organisationen", "Sammenfatning", "De største risici",
                 "Hvor langt tallene kan bruges", "Datafingeraftryk"):
        assert text in body


def test_powerpoint_file(demo):
    files = check_package(demo.management_report_pptx(), "ppt/presentation.xml")
    slides = sorted(n for n in files if n.startswith("ppt/slides/slide"))
    assert len(slides) == 8
    for name in slides:                                   # shape ids are unique on each slide
        tree = ElementTree.fromstring(files[name].encode())
        ids = [e.get("id") for e in tree.iter("{http://schemas.openxmlformats.org/presentationml/2006/main}cNvPr")]
        assert len(ids) == len(set(ids))
    assert "The largest risks" in "".join(files.values())


def test_text_is_escaped():
    doc = ooxml.Document("x")
    doc.paragraph("<b>&\x01\"'")
    doc.table([["a<", "b&"], ["c", "d"]])
    body = parts(doc.save())["word/document.xml"]
    ElementTree.fromstring(body.encode())
    assert "&lt;b&gt;&amp;&quot;'" in body and "\x01" not in body
    deck = ooxml.Presentation("<x>", footer="&")
    deck.slide("<t>").text(1, 1, 1, 1, ["</a:t>"])
    check_package(deck.save(), "ppt/presentation.xml")


def test_change_since_the_last_closed_period():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    svc.close_period("2026-11")
    d = svc.management_report()
    assert d["previous"]["period"] == "2026-11"
    assert any(line.startswith("Since 2026-11") for line in d["summary"])
    assert "Since the last closed period" in parts(svc.management_report_docx())["word/document.xml"]
    assert svc.verify_audit()["ok"]


def test_api(monkeypatch):
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation import host_check
    from riskmesh.presentation.api import create_app
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    assert client.get("/api/reports/management?language=da").json()["summary"][0].startswith("Vi forventer")
    r = client.get("/api/reports/management?format=docx")
    assert r.status_code == 200 and "wordprocessingml" in r.headers["content-type"]
    assert r.headers["content-disposition"].endswith('.docx"')
    r = client.get("/api/reports/management?format=pptx")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert client.get("/api/reports/management?format=pdf").status_code == 422


def test_the_command_line(tmp_path, capsys, monkeypatch):
    from riskmesh.presentation.cli import main
    monkeypatch.chdir(tmp_path)
    assert main(["demo"]) == 0
    capsys.readouterr()
    assert main(["report", "board.pptx", "--language", "da"]) == 0
    assert "Report written to board.pptx" in capsys.readouterr().out
    check_package((tmp_path / "board.pptx").read_bytes(), "ppt/presentation.xml")
    assert main(["report", "board.pdf"]) != 0


def test_the_dialog(tmp_path, monkeypatch, demo):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.gui.dialogs import ManagementReportDialog
    dialog = ManagementReportDialog(demo)
    assert dialog.unit.count() == len(demo.list_business_units()) + 1
    dialog.language.setCurrentIndex(1)
    target = tmp_path / "report.docx"
    monkeypatch.setattr(widgets.QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    monkeypatch.setattr(widgets.QMessageBox, "information", lambda *a, **k: None)
    assert dialog.save("docx") == str(target)
    assert "Risikorapport" in parts(target.read_bytes())["word/document.xml"]
