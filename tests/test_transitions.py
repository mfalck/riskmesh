"""Transition matrices between the heat-map levels of closed periods."""

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import transitions
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import _period_transitions
from riskmesh.services.demo import seed_demo


def risk(name, likelihood, impact, eal=100.0):
    return {"name": name, "likelihood": likelihood, "impact": impact, "score": likelihood * impact,
            "eal_inherent": eal, "eal_residual": eal}


# -- the domain ---------------------------------------------------------------------------------------

def test_moves_and_the_matrix():
    first = {"a": risk("A", 2, 2), "b": risk("B", 4, 4), "c": risk("C", 1, 3), "gone": risk("Gone", 1, 1)}
    second = {"a": risk("A", 3, 4), "b": risk("B", 2, 3), "c": risk("C", 1, 3, eal=120.0), "new": risk("New", 5, 5)}
    m = {x["id"]: x for x in transitions.moves(first, second)}
    assert (m["a"]["from"], m["a"]["to"], m["a"]["direction"]) == ("Medium", "High", "worse")
    assert (m["b"]["from"], m["b"]["to"], m["b"]["direction"]) == ("Very High", "Medium", "better")
    assert m["c"]["direction"] == "same" and not m["c"]["same_estimate"]  # the expected loss changed
    assert m["new"]["direction"] == "new" and m["gone"]["direction"] == "removed"
    out = transitions.matrix(list(m.values()))
    assert out["counts"]["Medium"]["High"] == 1 and out["counts"]["Very High"]["Medium"] == 1
    assert out["counts"]["new"]["Very High"] == 1 and out["counts"]["Very Low"]["removed"] == 1
    assert out["summary"] == {"moves": 3, "same": 1, "worse": 1, "better": 1, "same_estimate": 0, "new": 1,
                              "removed": 1}
    assert sum(sum(row.values()) for row in out["counts"].values()) == 5


def test_risks_without_a_score_are_not_in_the_period():
    m = transitions.moves({"a": {"name": "A", "score": None}}, {"a": risk("A", 1, 1)})
    assert m[0]["direction"] == "new"


def test_unchanged_throughout_needs_the_same_estimate_in_every_pair():
    p1, p2, p3 = {"a": risk("A", 2, 2), "b": risk("B", 2, 2)}, {"a": risk("A", 2, 2), "b": risk("B", 2, 3)}, \
        {"a": risk("A", 2, 2), "b": risk("B", 2, 2)}
    pairs = [("1", "2", transitions.moves(p1, p2)), ("2", "3", transitions.moves(p2, p3))]
    assert transitions.unchanged_throughout(pairs) == [{"id": "a", "name": "A", "level": "Medium", "periods": 3}]


# -- the service --------------------------------------------------------------------------------------

@pytest.fixture
def series(svc):
    """2026-10, -11 and -12 closed; between the first two one risk became much more frequent."""
    seed_demo(svc)
    svc.close_period("2026-10")
    first = next(r for r in svc.list_risks() if r.name == "Fire at headquarters")  # likelihood 1 of 5
    svc.update_risk(first.id, frequency={"type": "poisson", "rate": 50.0},
                    residual_frequency={"type": "poisson", "rate": 50.0})
    svc.close_period("2026-11")
    svc.close_period("2026-12")
    return svc, first.id


def test_two_periods(series):
    svc, changed = series
    t = svc.transitions("2026-10", "2026-11")
    moved = [m for p in t["pairs"] for m in p["moves"]]
    assert [m["id"] for m in moved] == [changed] and moved[0]["direction"] == "worse"
    assert t["summary"]["worse"] == 1 and t["summary"]["moves"] == len(svc.list_risks())
    assert t["unchanged_throughout"] == []  # only for a series


def test_a_series_of_months_adds_up_and_finds_unchanged_estimates(series):
    svc, changed = series
    t = svc.transitions(period_type="month")
    assert t["periods"] == ["2026-10", "2026-11", "2026-12"] and len(t["pairs"]) == 2
    assert t["summary"]["moves"] == 2 * len(svc.list_risks())
    unchanged = {u["id"] for u in t["unchanged_throughout"]}
    assert changed not in unchanged and len(unchanged) == len(svc.list_risks()) - 1
    inherent = svc.transitions(period_type="month", basis="inherent")
    assert inherent["basis"] == "inherent" and inherent["summary"]["moves"] == t["summary"]["moves"]


def test_wrong_requests(series):
    svc, _ = series
    for kwargs in ({}, {"a": "2026-10"}, {"a": "2026-10", "b": "2026-11", "period_type": "month"},
                   {"period_type": "week"}, {"a": "2026-10", "b": "2026-11", "basis": "both"}):
        with pytest.raises(ValidationError):
            svc.transitions(**kwargs)
    with pytest.raises(ConflictError):
        svc.transitions(period_type="year")
    svc.reopen_period("2026-12", "Corrected estimates")
    with pytest.raises(ConflictError):
        svc.transitions("2026-11", "2026-12")


def test_cli_and_api(series, capsys):
    svc, _ = series
    _period_transitions(svc.transitions(period_type="month"))
    out = capsys.readouterr().out
    assert "From \\ to" in out and "worse" in out and "were they reviewed" in out
    with TestClient(create_app(svc, Settings(backend="memory"))) as client:
        response = client.get("/api/reports/transitions", params={"period_type": "month"})
    assert response.status_code == 200 and response.json()["summary"]["worse"] == 1
