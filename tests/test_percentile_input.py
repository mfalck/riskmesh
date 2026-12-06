"""The loss of one event from two percentiles, e.g. P50 and P80 (lognorm_percentiles)."""

import math

import pytest
from scipy import stats

from riskmesh.config import Settings
from riskmesh.domain import analytic, risk_model
from riskmesh.domain.curves import event_preview
from riskmesh.domain.decisions import scale_impact
from riskmesh.domain.errors import ValidationError
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

P50_P80 = {"dist": "lognorm_percentiles", "min": 0, "p_low": 50, "low": 40_000, "p_high": 80, "high": 90_000}


def test_the_curve_goes_through_the_two_percentiles():
    for spec in (P50_P80, {**P50_P80, "min": 5_000, "p_low": 20, "low": 30_000, "p_high": 95, "high": 900_000}):
        dist = risk_model.build_impact_distribution(spec)
        assert dist.ppf(spec["p_low"] / 100) == pytest.approx(spec["low"], rel=1e-12)
        assert dist.ppf(spec["p_high"] / 100) == pytest.approx(spec["high"], rel=1e-12)
        assert dist.ppf(0) == pytest.approx(spec["min"])   # no event costs less than the minimum


def test_known_answer_for_p50_and_p80():
    # ln X is normal: the median is e^mu and P80 = median * e^(sigma z80)
    sigma = math.log(90_000 / 40_000) / stats.norm.ppf(0.8)
    mean = 40_000 * math.exp(sigma ** 2 / 2)
    p99 = 40_000 * math.exp(sigma * stats.norm.ppf(0.99))
    preview = event_preview(P50_P80)
    assert preview["mean"] == pytest.approx(mean, rel=2e-3)
    assert preview["p99"] == pytest.approx(p99, rel=2e-3)
    assert preview["p50"] == pytest.approx(40_000, rel=2e-3) and preview["p80"] == pytest.approx(90_000, rel=2e-3)
    # the engines see the same distribution
    annual = analytic.annual_loss(({"type": "poisson", "rate": 1.0}, P50_P80))
    assert annual.mean == pytest.approx(mean, rel=1e-3)


@pytest.mark.parametrize("change", [{"p_low": 80, "p_high": 50}, {"p_high": 100}, {"p_low": 0},
                                    {"low": 90_000}, {"min": 40_000}, {"min": -1}, {"high": math.inf}])
def test_impossible_estimates_are_refused(change):
    with pytest.raises(ValueError):
        risk_model.check_impact({**P50_P80, **change})
    svc = RiskService(MemoryRepository())
    with pytest.raises(ValidationError):
        svc.impact_preview({**P50_P80, **change})


def test_a_control_scales_the_amounts_not_the_percentiles():
    scaled = scale_impact({**P50_P80, "min": 1_000}, 0.5)
    assert scaled == {**P50_P80, "min": 500, "low": 20_000, "high": 45_000}
    assert event_preview(scaled)["mean"] == pytest.approx(event_preview({**P50_P80, "min": 1_000})["mean"] / 2, rel=1e-3)


def test_stored_on_a_risk_and_through_the_excel_workbook():
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit(name="Unit")
    risk = svc.create_risk(unit.id, "Outage", frequency={"type": "poisson", "rate": 2.0},
                           impact=P50_P80)
    assert svc.get_risk(risk.id).impact == P50_P80
    content = svc.export_excel()
    other = RiskService(MemoryRepository())
    other.import_excel(content)
    assert other.list_risks()[0].impact == P50_P80


def test_api_preview():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from riskmesh.presentation.api import create_app
    with TestClient(create_app(RiskService(MemoryRepository()), Settings(backend="memory"))) as client:
        r = client.post("/api/impact/preview", json={"impact": P50_P80})
        assert r.status_code == 200 and set(r.json()) >= {"x", "pdf", "mean", "p50", "p80", "p90", "p99"}
        assert client.post("/api/impact/preview", json={"impact": {**P50_P80, "low": 100_000}}).status_code == 422
        assert "lognorm_percentiles" in client.get("/api/meta").json()["impact_distributions"]
