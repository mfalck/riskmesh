"""The curves the desktop application draws, and the lognormal given by its minimum, median and P90."""
import math

import pytest

from riskmesh.domain import curves, risk_model
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

ONE_A_YEAR = {"type": "poisson", "rate": 1.0}
SHIFTED = {"dist": "lognorm_min_p50_p90", "min": 0, "p50": 400_000, "p90": 1_000_000}


def test_shifted_lognormal_has_the_given_minimum_median_and_p90():
    d = risk_model.build_impact_distribution({"dist": "lognorm_min_p50_p90", "min": 10_000, "p50": 50_000,
                                              "p90": 200_000})
    assert d.ppf(0.5) == pytest.approx(50_000) and d.ppf(0.9) == pytest.approx(200_000)
    assert d.cdf(10_000) == pytest.approx(0.0)
    with pytest.raises(ValueError):
        risk_model.check_impact({"dist": "lognorm_min_p50_p90", "min": 0, "p50": 5, "p90": 5})


def test_risk_curves_of_one_event_a_year():
    c = curves.risk_curves(ONE_A_YEAR, SHIFTED)
    # one event a year, median 400k and P90 1M: expected 516k, VaR 10% about 1.38M, CVaR 10% about 2.05M
    assert c["expected_annual_loss"] == pytest.approx(516_000, rel=0.01)
    assert c["var_10"] == pytest.approx(1_380_000, rel=0.02)
    assert c["cvar_10"] == pytest.approx(2_050_000, rel=0.03)
    assert c["p_no_loss"] == pytest.approx(math.exp(-1), rel=1e-3)
    assert c["event"]["median"] == pytest.approx(400_000, rel=0.02)
    assert c["cdf"][0] == pytest.approx(math.exp(-1), rel=1e-3) and c["cdf"] == sorted(c["cdf"])
    assert sum(c["counts"]) > 0.999 and c["counts"][0] == pytest.approx(math.exp(-1))
    step = c["x"][1] - c["x"][0]
    assert sum(c["event_pdf"]) * step == pytest.approx(1, abs=0.02)  # a density of one event's loss


def test_sum_curves_with_fits():
    specs = [(ONE_A_YEAR, SHIFTED), ({"type": "poisson", "rate": 3}, {"dist": "fixed", "value": 10_000})]
    c = curves.sum_curves(specs)
    assert c["expected_annual_loss"] == pytest.approx(516_000 + 30_000, rel=0.01)
    assert len(c["lognormal_cdf"]) == len(c["x"]) == len(c["gamma_cdf"])
    assert c["lognormal"]["p90"] > 0 and c["gamma"]["p90"] > 0


def test_service_curves_of_risks_events_and_totals():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    risk = svc.list_risks()[0]
    svc.update_risk(risk.id, events=[
        {"name": "A", "frequency": {"type": "poisson", "rate": 1}, "impact": SHIFTED},
        {"name": "B", "frequency": {"type": "poisson", "rate": 2}, "impact": {"dist": "fixed", "value": 1_000}}])
    a = svc.get_risk(risk.id).events[0]["id"]
    one = svc.risk_curves(risk.id, residual=False, event_id=a)
    assert one["expected_annual_loss"] == pytest.approx(516_000, rel=0.01)
    whole = svc.risk_curves(risk.id, residual=False)
    assert whole["expected_annual_loss"] >= one["expected_annual_loss"] + 1_900
    total = svc.total_curves()
    assert total["expected_annual_loss"] > 0 and total["cdf"][-1] > 0.99
    # a risk whose events take services down: the consequences are part of its loss
    outage = next((r for r in svc.list_risks() if r.outage_hours), None)
    if outage is not None:
        assert svc.risk_curves(outage.id)["expected_annual_loss"] > 0


def test_the_api_gives_the_curves_and_the_tail_heat_map():
    pytest.importorskip("httpx")
    from test_security import Api
    api = Api()
    unit = api.svc.create_business_unit("IT")
    risk = api.svc.create_risk(unit.id, "Outage", {"type": "poisson", "rate": 0.5},
                               {"dist": "lognorm_p10_p90", "p10": 10_000, "p90": 200_000})
    assert api.client.get("/api/curves").status_code == 401
    one = api.call("viewer", "GET", f"/api/risks/{risk.id}/curves").json()
    assert len(one["x"]) == len(one["cdf"]) and one["p_no_loss"] == pytest.approx(math.exp(-0.5))
    total = api.call("viewer", "GET", "/api/curves").json()
    assert total["expected_annual_loss"] == pytest.approx(one["expected_annual_loss"])
    tail = api.call("viewer", "GET", "/api/heatmap?tail_level=99&n_trials=1000").json()
    assert tail["tail"]["level"] == 99 and tail["points"][0]["tail_contribution"] > 0
    assert api.call("viewer", "GET", "/api/heatmap?tail_level=99&n_trials=10").status_code == 422
    assert "tail_contribution" not in api.call("viewer", "GET", "/api/heatmap").json()["points"][0]
