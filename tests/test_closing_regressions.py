"""
The errors that were found in closing-1 and closing-2. These tests only use what also existed then, so
they can be run on that code (5f07665, and 09f8e62 for the driver), where each fails because of the error itself.
"""

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

REAL_CLOSING = True  # see conftest.py

PASSWORD = "correct horse battery"


def one_risk(frequency, impact):
    svc = RiskService(MemoryRepository())
    svc.create_risk(svc.create_business_unit("IT").id, "R", frequency=frequency, impact=impact)
    return svc


def close(svc, key):
    """Closes the period, and accepts the figures that must be accepted."""
    run = svc.prepare_closing()
    figures = [u["id"] for u in run.report["closing"]["uncertain"]]
    svc.close_period(key, accept={"run_id": run.id, "figures": figures, "reason": "Accepted in a test"}
                     if figures else None)


@pytest.mark.parametrize("p, figure", [(0.5, "p50"), (0.1, "p90")])
def test_a_closed_figure_is_possible_and_marked_when_it_is_uncertain(p, figure):
    marked = []
    for _ in range(3):  # the risk gets another id each time, so also other random numbers
        svc = one_risk({"type": "bernoulli", "p": p}, {"dist": "fixed", "value": 1e6})
        close(svc, "2026-10")
        assert getattr(svc.period_facts("2026-10", "total")[0], figure) in (0.0, 1e6)
        marked.append(svc.trend(figure)[0]["uncertain"])
    # Each mark rests on a 99.9% interval: now and then the simulated years fall so unevenly that the
    # figure looks certain, as the method allows (it happened in CI). Two such misses out of three
    # closings would take about one in a million; never marked at all would be a fault.
    assert sum(marked) >= 2, marked


def test_a_portfolio_with_10000_events_a_year_is_not_refused():
    class Started(Exception):
        pass

    def progress(_blocks, _what):
        raise Started

    svc = one_risk({"type": "poisson", "rate": 10_000}, {"dist": "lognorm_p10_p90", "p10": 100, "p90": 2000})
    with pytest.raises(Started):
        svc.calculate_closing(progress)


def test_a_weak_correlation_does_not_remove_a_shared_driver():
    """Ten risks with one strong driver: a chain of 0.01 lowered P99 of the total by 47% (closing-1, closing-2)."""
    def total(correlated):
        svc = RiskService(MemoryRepository())
        unit = svc.create_business_unit("IT")
        driver = svc.create_driver("Common cause", uncertainty=2.5)
        risks = [svc.create_risk(unit.id, f"R{n}", frequency={"type": "poisson", "rate": 2},
                                 impact={"dist": "lognorm_p10_p90", "p10": 2e4, "p90": 2e5}) for n in range(10)]
        for r in risks:
            svc.create_driver_effect(driver.id, r.id, frequency_sensitivity=1.0)
        for a, b in zip(risks, risks[1:]) if correlated else []:
            svc.create_correlation(a.id, b.id, 0.01)
        return svc.calculate_closing()["residual"]["total"]["p99"]

    assert total(True) == pytest.approx(total(False), rel=0.03)


def test_a_viewer_cannot_recalculate_a_closing():
    svc = one_risk({"type": "poisson", "rate": 1}, {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e5})
    run = svc.prepare_closing()
    token = svc.issue_token(svc.create_user("vera", "viewer", PASSWORD).id)[0]
    svc.create_user("ada", "admin", PASSWORD)
    with TestClient(create_app(svc, Settings(backend="memory", auth_mode="local"))) as client:
        r = client.post(f"/api/runs/{run.id}/reproduce", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
