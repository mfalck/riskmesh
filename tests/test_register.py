"""The risk register for reading: its figures come from one run, percentiles are never added up, and it is not imported."""

import csv
import io
import os

import pytest
from openpyxl import load_workbook

from riskmesh.domain.errors import NotFoundError, PermissionDenied, ValidationError
from riskmesh.domain.models import AuditEntry
from riskmesh.services import RiskService, assess
from riskmesh.services.demo import seed_demo
from riskmesh.services.register import TEXT
from riskmesh.storage import MemoryRepository

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def make():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc


@pytest.fixture(scope="module")
def demo():
    return make()


def sheet(content, number=1):
    ws = load_workbook(io.BytesIO(content)).worksheets[number]
    return ws, [list(r) for r in ws.iter_rows(values_only=True)]


def test_the_figures_and_the_total_are_those_of_the_run(demo):
    d = demo.risk_register()
    run = demo.get_run(d["run"]["id"])
    after, before = run["residual"], run["inherent"]
    assert d["run"]["fingerprint"] == demo.analysis_fingerprint(run["run"]["params"])
    assert d["total"] == {"inherent_expected_loss": before["total"]["mean"], "residual_expected_loss": after["total"]["mean"],
                          **{p: after["total"][p] for p in ("p50", "p80", "p90")}}
    by_id = {r["id"]: r for r in after["risks"]}
    assert len(d["risks"]) == len(by_id) == 7
    for r in d["risks"]:
        assert (r["residual_expected_loss"], r["p80"]) == (by_id[r["id"]]["mean"], by_id[r["id"]]["p80"])
        assert r["residual_score"] == r["residual_likelihood"] * r["residual_consequence"]
    # the total is not the sum of the rows
    assert d["total"]["p90"] != pytest.approx(sum(r["p90"] for r in d["risks"]), rel=0.01)
    assert demo.reproduce_run(d["run"]["id"])["reproducible"]


def test_a_bad_year_is_the_p90_in_every_report():
    from riskmesh.services import customer_report
    for language, bad, defined in (("en", "Bad year", "P90 is a bad year"),
                                   ("da", "Dårligt år", "P90 er et dårligt år")):
        assert any(defined in t[language] for t in TEXT.values())
        assert not any(defined.replace("P90", "P80") in t[language] for t in TEXT.values())
        assert ["P90" in h for h in customer_report.TEXT["loss_head"][language].split("|") if bad in h] == [True]


def test_a_unit_has_its_own_run_and_total(demo):
    finance = next(u for u in demo.list_business_units() if u.name == "Finance")
    d = demo.risk_register(finance.id)
    assert d["scope"] == {"unit_id": finance.id, "unit": "Finance", "count": 1, "partial": False}
    whole = demo.risk_register()
    assert d["run"]["fingerprint"] != whole["run"]["fingerprint"] and d["total"]["p80"] < whole["total"]["p80"]
    with pytest.raises(NotFoundError):
        demo.risk_register("nowhere")


def test_chosen_risks_have_no_total_of_percentiles(demo):
    ids = [r.id for r in demo.list_risks()]
    d = demo.risk_register(risk_ids=ids[:2])
    assert d["scope"]["partial"] and {r["id"] for r in d["risks"]} == set(ids[:2])
    assert d["total"]["residual_expected_loss"] == pytest.approx(sum(r["residual_expected_loss"] for r in d["risks"]))
    assert [d["total"][p] for p in ("p50", "p80", "p90")] == [None, None, None]
    assert not demo.risk_register(risk_ids=ids)["scope"]["partial"]     # all of them: the run's total is theirs
    with pytest.raises(ValidationError, match="not in"):
        demo.risk_register(risk_ids=["unknown"])
    with pytest.raises(ValidationError, match="no risks"):
        demo.risk_register(risk_ids=[])
    with pytest.raises(ValidationError, match="no risks"):
        RiskService(MemoryRepository()).risk_register()


@pytest.mark.parametrize("language", ["en", "da"])
def test_the_workbook(demo, language):
    content = demo.export_register("xlsx", language=language)
    d = demo.risk_register()
    ws, rows = sheet(content)
    head = TEXT["head"][language].split("|")
    at = rows.index(head)
    assert [r[1] for r in rows[at + 1:at + 8]] == [r["name"] for r in d["risks"]]
    assert rows[-1][1] == TEXT["total"][language] and rows[-1][13] == pytest.approx(d["total"]["p90"])
    assert rows[-2] == [None] * len(head)       # apart from the rows: sorting them leaves the total alone
    assert ws.auto_filter.ref.endswith(str(at + 8))
    assert any(TEXT["no_owner"][language] in r for r in rows)
    _, readme = sheet(content, 0)
    text = "\n".join(str(v) for r in readme for v in r if v)
    assert d["run"]["fingerprint"] in text and "DKK" in text and TEXT["demo"][language] in text
    assert all(note in text for note in TEXT["notes"][language].split("|"))


def test_it_says_when_a_figure_is_converted_from_a_score():
    svc = make()
    risk = svc.list_risks()[0]
    risk.sheet_source = {"from_score": True}
    svc.repo.save(risk)
    _, rows = sheet(svc.export_register())
    assert "converted from a score" in next(r for r in rows if r[1] == risk.name)[20]


def test_the_imports_refuse_it(demo):
    content = demo.export_register()
    for read in (demo.import_excel, demo.preview_sheet, assess.read_sheet):
        with pytest.raises(ValidationError, match="made for reading"):
            read(content)
    # also when a person has saved it again, and with the first sheet renamed
    wb = load_workbook(io.BytesIO(content))
    wb.worksheets[0].title = "x"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ValidationError, match="made for reading"):
        demo.preview_sheet(buf.getvalue())
    assert demo.import_excel(demo.export_excel(), dry_run=True)     # the full export still is


def test_csv_has_the_same_figures_under_stable_names(demo):
    d = demo.risk_register()
    rows = list(csv.DictReader(io.StringIO(demo.export_register("csv").decode("utf-8-sig"))))
    assert [r["row"] for r in rows] == ["risk"] * 7 + ["total"]
    assert float(rows[0]["p90"]) == d["risks"][0]["p90"] and float(rows[-1]["p90"]) == d["total"]["p90"]
    assert {r["fingerprint"] for r in rows} == {d["run"]["fingerprint"]} and rows[0]["demo_data"].startswith("DEMO DATA")


def test_a_csv_for_a_danish_excel(demo):
    d = demo.risk_register()
    content = demo.export_register("csv", danish_excel=True)
    assert content.startswith(b"\xef\xbb\xbf")                      # æøå
    rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), delimiter=";"))
    plain = list(csv.DictReader(io.StringIO(demo.export_register("csv").decode("utf-8-sig"), newline="")))
    assert len(rows) == len(plain) == 8 and rows[0].keys() == plain[0].keys()
    for danish, other, risk in zip(rows, plain, [*d["risks"], d["total"]], strict=True):
        assert "." not in danish["p90"] and float(danish["p90"].replace(",", ".")) == risk["p90"]
        for column, value in other.items():       # everything but the decimals is the same
            assert danish[column] == value or danish[column] == value.replace(".", ","), column
    with pytest.raises(ValidationError, match="CSV"):
        demo.export_register("xlsx", danish_excel=True)


def test_text_is_never_a_formula():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("=1+1")
    risk = svc.create_risk(unit.id, "=2+2", frequency={"type": "poisson", "rate": 1},
                           impact={"dist": "fixed", "value": 10}, description="@SUM(1)")
    svc.create_control(unit.id, "=3+3", risk_ids=[risk.id])
    book = load_workbook(io.BytesIO(svc.export_register()))
    assert not [c.coordinate for ws in book for r in ws.iter_rows() for c in r if c.data_type == "f"]
    for danish in (False, True):
        assert "'=2+2" in svc.export_register("csv", danish_excel=danish).decode("utf-8")


def test_every_file_is_in_the_audit_log_and_a_viewer_may_make_one():
    svc = make()
    svc.risk_register()                          # looking is not an export
    assert not svc.repo.list(AuditEntry, action="EXPORT")
    svc.role = "viewer"
    svc.export_register("xlsx")
    svc.export_register("csv", risk_ids=[svc.list_risks()[0].id])
    with pytest.raises(PermissionDenied):
        svc.create_business_unit("no")
    entries = sorted(svc.repo.list(AuditEntry, action="EXPORT"), key=lambda e: e.seq)
    assert "7 risks, the whole organisation" in entries[0].details and "1 chosen risks" in entries[1].details
    assert entries[0].changes["fingerprint"][1] == svc.risk_register()["run"]["fingerprint"]
    assert len(entries[0].changes["file_sha256"][1]) == 64
    assert svc.verify_audit()["ok"]


def test_wrong_format_or_language(demo):
    for args in (("pdf",), ("xlsx", None, None, "xx")):
        with pytest.raises(ValidationError):
            demo.export_register(*args)


def test_api():
    from fastapi.testclient import TestClient

    from riskmesh.config import Settings
    from riskmesh.presentation.api import create_app
    svc = make()
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    d = client.get("/api/register").json()
    assert len(d["risks"]) == 7 and d["total"]["p80"] > 0
    ids = [r["id"] for r in d["risks"][:2]]
    assert client.get("/api/register", params={"risk_id": ids}).json()["scope"]["count"] == 2
    r = client.get("/api/register", params={"format": "xlsx", "language": "da"})
    assert r.status_code == 200 and "riskmesh-register.xlsx" in r.headers["content-disposition"]
    assert sheet(r.content)[0].title == "Risikoregister"
    assert client.get("/api/register", params={"format": "csv"}).headers["content-type"].startswith("text/csv")
    r = client.get("/api/register", params={"format": "csv", "danish_excel": True})
    assert ";p90;" in r.text and client.get("/api/reports/facts.csv?danish_excel=true").text.startswith("\ufeffdemo_data;period_key;")
    assert client.get("/api/register", params={"format": "pdf"}).status_code in (400, 422)


def test_command_line(tmp_path, monkeypatch):
    from riskmesh.presentation import cli
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "riskmesh.toml"
    config.write_text('[storage]\nbackend = "json"\njson_path = "d.json"\n', encoding="utf-8")
    data = ["--config", str(config)]
    assert not cli.main([*data, "demo"])
    assert not cli.main([*data, "register", "r.xlsx", "--unit", "Finance", "--language", "da"])
    assert "Finance" in sheet((tmp_path / "r.xlsx").read_bytes())[1][0][0]
    assert not cli.main([*data, "register", "r.csv", "--risk", "Payment fraud"])
    assert "Payment fraud" in (tmp_path / "r.csv").read_text("utf-8-sig")
    assert not cli.main([*data, "register", "da.csv", "--danish-excel"])
    assert ";p90;" in (tmp_path / "da.csv").read_text("utf-8-sig")
    assert cli.main([*data, "register", "r.pdf"])
    assert not (tmp_path / "r.pdf").exists()


def test_the_desktop_dialog(demo, tmp_path, monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.gui.dialogs import RegisterDialog
    dialog = RegisterDialog(demo, shown=[demo.list_risks()[0].id])
    assert dialog.included.text().startswith("7 risks")
    dialog.only_shown.setChecked(True)
    assert dialog.included.text().startswith("1 risks") and "no total" in dialog.included.text()
    target = tmp_path / "x.xlsx"
    monkeypatch.setattr(widgets.QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    monkeypatch.setattr(widgets.QMessageBox, "information", lambda *a, **k: None)
    assert dialog.save("xlsx") == str(target) and sheet(target.read_bytes())[1][-1][11] is None
    from riskmesh.gui import i18n
    asked = []
    target = tmp_path / "x.csv"
    monkeypatch.setattr(widgets.QFileDialog, "getSaveFileName",
                        lambda *a, **k: (asked.append(a[-1]), (str(target), a[-1].split(";;")[0]))[1])     # as it stands
    before = i18n.language()
    try:
        for language, mark in (("en", ",p90,"), ("da", ";p90;")):
            i18n.set_language(language)
            dialog.save("csv")
            assert mark in target.read_text("utf-8-sig")
    finally:
        i18n.set_language(before)
    assert asked[1].startswith("CSV til dansk Excel") and asked[1].count(";;") == 1
    empty = RegisterDialog(RiskService(MemoryRepository()))
    assert not empty.excel.isEnabled()
    assert app
