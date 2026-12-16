"""How much is calculated: exact while browsing, simulated (when the risks depend on each other) for reports."""

import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings, load_settings
from riskmesh.services.datasets import seed


@pytest.fixture(scope="module")
def demo():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    seed(svc, "demo")
    return svc


def test_the_modes_come_from_the_config(tmp_path):
    path = tmp_path / "riskmesh.toml"
    path.write_text('[analysis]\ninteractive = "full"\nreports = "exact"\n', encoding="utf-8")
    s = load_settings(path)
    assert (s.interactive, s.reports) == ("full", "exact")
    assert make_service(Settings(backend="memory", interactive="full")).calculation["interactive"] == "full"
    path.write_text('[analysis]\ninteractive = "sometimes"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"analysis.interactive"):
        load_settings(path)


def test_exact_while_browsing_and_full_for_reports(demo):
    assert demo.calculation == {"interactive": "exact", "reports": "full"}
    why = demo.dependence()
    assert why and "correlated" in why
    engine, note, vary = demo.engine_for("interactive")
    assert engine == "analytic" and note.startswith("Exact, as if the risks were independent")
    engine, note, vary = demo.engine_for("reports")
    assert engine == "monte_carlo" and note.startswith("Simulated, because")
    assert demo.engine_for("interactive", full=True)[0] == "monte_carlo"
    with pytest.raises(Exception):
        demo.engine_for("sometimes")


def test_independent_risks_are_exact_in_both_modes():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    assert svc.dependence() is None
    assert svc.engine_for("reports") == ("analytic", None, False)


def test_objectives_follow_the_reports_mode(demo):
    # whether a tolerance holds is a verdict: with the dependence by default, as in the reports
    full = demo.objective_overview()
    assert full["engine"] == "monte_carlo" and full["note"].startswith("Simulated")
    exact = demo.objective_overview(full=False)
    assert exact["engine"] == "analytic" and "left out" in exact["note"]


def test_the_customer_report_says_how_it_was_calculated(demo):
    customer = demo.list_customers()[0]
    report = demo.customer_report(customer.id)
    assert report["method"]["engine"] == "monte_carlo" and report["method"]["n_trials"] == 50_000
    assert "simulated years" in demo.customer_report_html(customer.id)


def test_the_api_says_how_much_it_calculates(demo):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from riskmesh.presentation.api import create_app
    with TestClient(create_app(demo, Settings(backend="memory"))) as client:
        c = client.get("/api/analysis/calculation").json()
        assert c["interactive"] == "exact" and c["reports"] == "full" and "correlated" in c["dependence"]
        assert client.get("/api/objectives/overview").json()["engine"] == "monte_carlo"
        assert client.get("/api/objectives/overview", params={"full": False}).json()["engine"] == "analytic"
