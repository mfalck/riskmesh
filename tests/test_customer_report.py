"""Customer assurance report (data and printable page)."""

from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import audit
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository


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
