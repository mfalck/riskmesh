"""
The three errors that were found in closing-1. These tests only use what also existed then, so
they can be run on that code (5f07665), where each of them fails because of the error itself.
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
    assert marked == [True, True, True]


def test_a_portfolio_with_10000_events_a_year_is_not_refused():
    class Started(Exception):
        pass

    def progress(_blocks, _what):
        raise Started

    svc = one_risk({"type": "poisson", "rate": 10_000}, {"dist": "lognorm_p10_p90", "p10": 100, "p90": 2000})
    with pytest.raises(Started):
        svc.calculate_closing(progress)


def test_a_viewer_cannot_recalculate_a_closing():
    svc = one_risk({"type": "poisson", "rate": 1}, {"dist": "lognorm_p10_p90", "p10": 1e4, "p90": 1e5})
    run = svc.prepare_closing()
    token = svc.issue_token(svc.create_user("vera", "viewer", PASSWORD).id)[0]
    svc.create_user("ada", "admin", PASSWORD)
    with TestClient(create_app(svc, Settings(backend="memory", auth_mode="local"))) as client:
        r = client.post(f"/api/runs/{run.id}/reproduce", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
