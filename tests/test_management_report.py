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
    # only controls that pay for themselves are recommended
    assert d["controls"] and all(c["net"] > 0 for c in d["controls"])
    losing = [c["name"] for c in demo.control_values(tail=False)["controls"]
              if c.get("status") != "IMPLEMENTED" and c.get("net_benefit") is not None and c["net_benefit"] <= 0]
    assert losing and not set(losing) & {c["name"] for c in d["controls"]}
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
    # the demo has insurance, estimates its controls contradict, decisions to make and a failed control: a slide of each
    assert len(slides) == 12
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
    # nothing was changed: the exact figure is the closed one, not a simulation's sampling error from it
    assert "The expected loss is unchanged since 2026-11." in d["summary"]
    assert d["expected_now"] == pytest.approx(d["previous"]["mean"], rel=0.005)
    assert "Since the last closed period" in parts(svc.management_report_docx())["word/document.xml"]
    assert svc.verify_audit()["ok"]


def test_api(monkeypatch):
    from coremesh.http import host_check
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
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


# -- how uncertain the figures are ---------------------------------------------------------------------

def test_amounts_are_rounded_to_two_significant_digits():
    from riskmesh.services.management_report import Formatter
    f = Formatter("da", "DKK")
    assert (f.rough(383_141), f.rough(1_234_567), f.rough(98), f.rough(0)) == \
        ("380.000 DKK", "1.200.000 DKK", "98 DKK", "0 DKK")
    assert f.band(1_000_000, {"low": 512_345, "high": 2_049_999}) == "1.000.000 DKK (90%: 510.000 DKK til 2.000.000 DKK)"


def test_the_key_figures_have_ranges_around_them(demo):
    d = demo.management_report()
    for k in ("mean", "p80", "p99", "tvar99"):
        assert d["bands"][k]["low"] < d["total"][k] < d["bands"][k]["high"]
    assert any(s.startswith("The estimates are uncertain: with 90% probability") for s in d["summary"])
    assert "errors of the estimates" in d["ranges_note"]
    assert "Narrow" not in " ".join(d["summary"]) or any(a["status"] == "uncertain" for a in d["appetite"])


def test_an_appetite_kept_only_at_the_estimates_is_uncertain():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "Ransomware", frequency={"type": "poisson", "rate": 0.5},
                    impact={"dist": "lognorm_p10_p90", "p10": 100_000, "p90": 2_000_000}, estimate_source="judgement")
    p99 = svc.management_report()["total"]["p99"]
    svc.create_appetite("Board appetite", points=[{"loss": p99 * 1.05, "probability": 0.01}])
    d = svc.management_report()
    a = d["appetite"][0]
    assert (a["breached"], a["status"]) == (False, "uncertain") and 0.05 <= a["share_breached"] <= 0.95
    text = " ".join(d["summary"])
    assert "cannot say whether Board appetite is kept" in text and "within every risk appetite" not in text
    word = document_text(svc.management_report_docx())
    assert "UNCERTAIN (" in word and "two significant digits" in word


def document_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        return z.read("word/document.xml").decode("utf-8")


def test_insurance_is_in_the_report(demo):
    """The demo's cyber policy: its premium, what it recovers, and the year in a hundred with and without it."""
    d = demo.management_report()
    i = d["insurance"]
    assert [p["name"] for p in i["policies"]] == ["Cyber insurance"] and i["premium"] == 125_000
    assert i["gross"]["mean"] == pytest.approx(d["total"]["mean"])
    assert i["net_with_premium"]["mean"] == pytest.approx(i["gross"]["mean"] - i["recovered_mean"] + i["premium"])
    assert i["net_with_premium"]["p99"] < i["gross"]["p99"]
    assert any(s.startswith("Insurance costs") for s in d["summary"])
    assert "Forsikring koster" in " ".join(demo.management_report(language="da")["summary"])
    files = parts(demo.management_report_docx())
    assert "Cyber insurance" in files["word/document.xml"] and "judged before insurance" in files["word/document.xml"]
    deck = parts(demo.management_report_pptx())
    assert any("Cyber insurance" in text for name, text in deck.items() if name.startswith("ppt/slides/slide"))
