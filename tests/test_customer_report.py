"""Customer assurance report (data and printable page)."""

import html
import io
import os
import re
import struct
import zipfile
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import audit
from riskmesh.domain.errors import ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.customer_report import CustomerFormatter
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def bank(svc):
    return next(c for c in svc.list_customers() if "DORA" in c.regulations)


def test_report_content_and_fingerprint(svc):
    seed_demo(svc)
    r = svc.customer_report(bank(svc).id)
    assert r["customer"]["name"] == "East Savings Bank" and r["provider"]["lei"]
    assert [s["name"] for s in r["services"]] == ["Citizen self-service portal"]
    assert r["supply_chain"][0]["rank"] == 1 and {x["provider"] for x in r["supply_chain"]} >= {"Hyperscale DC GmbH"}
    assert {x["name"] for x in r["risks"]} >= {"Database outage", "Ransomware attack"}
    assert r["penalty_exposure"]["mean"] > 0
    assert any(o["name"].startswith("Citizen portal") for o in r["objectives"])
    # the demo's running incident hits the bank, its 4 h notification is overdue
    assert r["incidents"] and r["incidents"][-1]["notification"] == "overdue"
    body = {k: v for k, v in r.items() if k != "report_hash"}
    assert r["report_hash"] == audit.sha256(body)
    assert r["integrity"]["audit_seq"] > 0


def test_customer_without_dora_has_no_supply_chain_table(svc):
    seed_demo(svc)
    town = next(c for c in svc.list_customers() if c.name == "North Municipality")
    r = svc.customer_report(town.id)
    assert r["supply_chain"] is None and r["suppliers"]


def test_html_is_escaped_and_printable():
    svc = RiskService(MemoryRepository())
    hq = svc.create_business_unit("HQ", organization_type="COMPANY")
    s = svc.create_service(hq.id, "Portal <b>")
    c = svc.create_customer("Evil <script>alert(1)</script>", service_ids=[s.id])
    page = svc.customer_report_html(c.id)
    assert "<script>alert" not in page and "Evil &lt;script&gt;" in page and "Portal &lt;b&gt;" in page
    assert "@media print" in page and "SHA-256" in page


def test_api():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    cid = bank(svc).id
    assert client.get(f"/api/customers/{cid}/report").json()["customer"]["name"] == "East Savings Bank"
    r = client.get(f"/api/customers/{cid}/report.html")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "Assurance report: East Savings Bank" in r.text


# -- a customer's report says nothing about other customers --------------------------------------

def _two_customers(b_penalty=50.0, b_critical=True, others=0, a_critical=True):
    """Customers A and B share a service a risk can take down; only B's own terms are varied."""
    svc = RiskService(MemoryRepository())
    ops = svc.create_business_unit("Operations", organization_type="COMPANY")
    shared = svc.create_service(ops.id, "Shared hosting", criticality="MEDIUM", outage_cost_per_hour=100)
    b_only = svc.create_service(ops.id, "B's own service", criticality="MEDIUM")
    a = svc.create_customer("Customer A", service_ids=[shared.id], penalty_per_hour=10, critical_function=a_critical,
                            own_loss_per_outage_hour=20)
    svc.create_customer("Customer B", service_ids=[shared.id, b_only.id], penalty_per_hour=b_penalty,
                        critical_function=b_critical)
    for i in range(others):
        svc.create_customer(f"Other {i}", service_ids=[shared.id], critical_function=True, penalty_per_hour=1_000)
    svc.create_objective("Hosting available", service_ids=[shared.id, b_only.id],
                         tolerance_loss=50_000, tolerance_probability=0.1)  # breached by B's penalty of 1,000,000
    svc.create_risk(ops.id, "Data centre outage", service_ids=[shared.id], outage_hours={"dist": "fixed", "value": 10},
                    frequency={"type": "poisson", "rate": 1.0}, impact={"dist": "fixed", "value": 1000})
    return svc, a.id


def _seen_by_a(**kw):
    svc, a = _two_customers(**kw)
    r = svc.customer_report(a)
    for volatile in ("generated_at", "report_hash", "integrity"):
        r.pop(volatile)
    for s in r["services"]:
        s.pop("id")
        s.pop("supplier_ids")
    page = svc.customer_report_html(a)
    page = page[page.index("<h2>"):page.index("<footer>")]  # the content; the footer has the time and the hashes
    return r, page


def test_another_customers_terms_do_not_change_a_customers_report():
    base = _seen_by_a()
    for other in (dict(b_penalty=1_000_000), dict(b_critical=False), dict(others=5)):
        assert _seen_by_a(**other) == base, other


def test_the_report_shows_the_customers_own_figures_and_no_provider_totals():
    r, page = _seen_by_a()
    assert "ours" not in r["analysis"] and r["analysis"]["customer"]["mean"] > 0
    assert r["penalty_exposure"]["mean"] > 0
    risk = r["risks"][0]
    assert set(risk) == {"name", "likelihood", "annual_probability"} and 1 <= risk["likelihood"] <= 5
    assert "Expected loss" not in page and "Our loss from the risks to your services" not in page


def test_a_shared_service_finding_is_told_from_the_customers_side():
    r, _ = _seen_by_a(others=5)
    finding = [p for p in r["open_points"] if "critical function" in p]
    assert finding == ["Shared hosting: Supports your critical function but is not rated critical or high"]
    r, _ = _seen_by_a(a_critical=False)
    assert not [p for p in r["open_points"] if "critical function" in p]
def document(content):
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        for name in z.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(z.read(name))
        return z.namelist(), z.read("word/document.xml").decode("utf-8")


@pytest.mark.parametrize("language", ["en", "da"])
def test_the_word_document_and_the_page_say_the_same(svc, language):
    seed_demo(svc)
    cid = bank(svc).id
    _, body = document(svc.customer_report_docx(cid, language))
    page = svc.customer_report_html(cid, language)
    in_word = [html.unescape(t) for t in re.findall(r'<w:t [^>]*>([^<]*)</w:t>', body)]
    shown = html.unescape(re.sub(r"<[^>]+>", " ", page))
    for text in in_word:
        if not re.search(r"SHA-256|RiskMesh", text):          # the time and the fingerprint are the report's own
            assert text.replace("•\t", "") in shown, text
    assert ("Kunderapport: East Savings Bank" if language == "da" else "Assurance report: East Savings Bank") in in_word


def test_the_danish_report_has_no_english_sentences(svc):
    seed_demo(svc)
    cid = bank(svc).id
    english = {html.unescape(x) for x in re.findall(r"<(?:li|h2|th|p)[^>]*>([^<]+)<", svc.customer_report_html(cid))}
    danish = {html.unescape(x) for x in re.findall(r"<(?:li|h2|th|p)[^>]*>([^<]+)<", svc.customer_report_html(cid, "da"))}
    assert english & danish <= {"Service", "Type", "Status", "LEI", "KPI"}


def test_names_stay_as_they_are_in_danish():
    f = CustomerFormatter("da", "DKK")
    assert f.point("Supplier 'Open': country not set.") == "Leverandør 'Open': landet er ikke angivet."
    assert f.point("High: Critical supplier without an exit plan") == "High: Kritisk leverandør uden exitplan"
    assert f.point("A: B: Critical supplier without an exit plan") == "A: B: Kritisk leverandør uden exitplan"
    assert f.point("Something new") == "Something new"


def test_word_with_a_logo_language_and_api(svc, tmp_path):
    seed_demo(svc)
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 40, 20) + b"\x08\x06\0\0\0")
    svc.logo_path = str(logo)
    cid = bank(svc).id
    names, body = document(svc.customer_report_docx(cid))
    assert "word/media/image1.png" in names and 'r:embed="rIdP1"' in body
    with pytest.raises(ValidationError):
        svc.customer_report_docx(cid, "xx")
    client = TestClient(create_app(svc, Settings(backend="memory", api_key=None)))
    r = client.get(f"/api/customers/{cid}/report.docx", params={"language": "da"})
    assert r.status_code == 200 and "East-Savings-Bank" in r.headers["content-disposition"]
    assert "Kunderapport" in document(r.content)[1]


def test_the_desktop_dialog(svc, tmp_path, monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from riskmesh.gui.dialogs import CustomerReportDialog
    seed_demo(svc)
    dialog = CustomerReportDialog(svc, bank(svc).id)
    monkeypatch.setattr(widgets.QMessageBox, "information", lambda *a, **k: None)
    for kind, start in (("docx", b"PK"), ("html", b"<!doctype")):
        target = tmp_path / f"x.{kind}"
        monkeypatch.setattr(widgets.QFileDialog, "getSaveFileName", lambda *a, t=target, **k: (str(t), ""))
        assert dialog.save(kind) == str(target) and target.read_bytes().startswith(start)
    assert dialog.customer.currentText() == "East Savings Bank" and app


def test_command_line(tmp_path):
    from riskmesh.presentation import cli
    config = tmp_path / "riskmesh.toml"
    config.write_text('[storage]\nbackend = "json"\njson_path = "d.json"\n', encoding="utf-8")
    data = ["--config", str(config)]
    assert not cli.main([*data, "demo"])
    for name, start in (("r.docx", b"PK"), ("r.html", b"<!doctype")):
        assert not cli.main([*data, "third-party", "report", "East Savings Bank", str(tmp_path / name), "--language", "da"])
        assert (tmp_path / name).read_bytes().startswith(start)
    assert cli.main([*data, "third-party", "report", "East Savings Bank", str(tmp_path / "r.pdf")])
