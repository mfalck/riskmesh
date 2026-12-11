"""Remembered heavy calculations (services/memo.py) and preparing them in the background (presentation/prepare.py)."""

import threading
import time

import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings, load_settings
from riskmesh.domain import risk_model
from riskmesh.services.datasets import seed
from riskmesh.services.memo import Memo


def test_the_memo_calculates_once_and_gives_copies():
    memo, calls = Memo(size=2), []

    def calculate():
        calls.append(1)
        return {"figures": [1, 2]}
    first = memo.get("a", calculate)
    first["figures"].append(3)   # the caller's own copy
    assert memo.get("a", calculate) == {"figures": [1, 2]} and len(calls) == 1
    memo.get("b", calculate)
    memo.get("c", calculate)     # "a" is forgotten: the least recently used
    assert "a" not in memo and "c" in memo


def test_a_failed_calculation_is_not_remembered_and_others_wait_for_a_running_one():
    memo = Memo()
    with pytest.raises(ValueError):
        memo.get("x", lambda: (_ for _ in ()).throw(ValueError("no")))
    assert "x" not in memo
    started, release, calls = threading.Event(), threading.Event(), []

    def slow():
        calls.append(1)
        started.set()
        release.wait(5)
        return 42
    results = []
    first = threading.Thread(target=lambda: results.append(memo.get("y", slow)))
    first.start()
    started.wait(5)
    second = threading.Thread(target=lambda: results.append(memo.get("y", slow)))
    second.start()
    time.sleep(0.05)
    release.set()
    first.join(5)
    second.join(5)
    assert results == [42, 42] and len(calls) == 1


@pytest.fixture()
def demo():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    seed(svc, "demo")
    return svc


def test_the_service_remembers_while_the_data_is_unchanged(demo, monkeypatch):
    runs = []
    original = risk_model.run_simulation
    monkeypatch.setattr(risk_model, "run_simulation", lambda *a, **k: runs.append(1) or original(*a, **k))
    first = demo.tail_contributions(20_000, 42, engine="monte_carlo")
    assert demo.tail_contributions(20_000, 42, engine="monte_carlo") == first and len(runs) == 1
    demo.simulation_report(20_000, 42, engine="monte_carlo")
    demo.simulation_report(20_000, 42, engine="monte_carlo")
    assert len(runs) == 2
    demo.tail_contributions(20_000, None, engine="monte_carlo")   # no seed: not repeatable, never remembered
    demo.tail_contributions(20_000, None, engine="monte_carlo")
    assert len(runs) == 4
    risk = demo.list_risks()[0]
    demo.update_risk(risk.id, frequency={"type": "poisson", "rate": 3.0})
    changed = demo.tail_contributions(20_000, 42, engine="monte_carlo")
    assert len(runs) == 5 and changed["tvar"] != first["tvar"]


def test_preparing_makes_the_full_figures_ready(demo, monkeypatch):
    done = demo.prepare_figures()
    assert done == ["tail contributions", "objectives", "appetite", "customer reports"]
    runs = []
    original = risk_model.run_simulation
    monkeypatch.setattr(risk_model, "run_simulation", lambda *a, **k: runs.append(1) or original(*a, **k))
    demo.heatmap(tail_level=99, n_trials=50_000, seed=42, tail_engine="auto")
    demo.objective_overview(full=True)
    demo.run_analysis("compare", "monte_carlo", n_trials=20_000, seed=42)
    assert runs == []   # all ready
    customer = demo.list_customers()[0]
    demo.customer_report(customer.id)
    assert runs == []   # the whole portfolio's figures were ready; the customer's own scope needs its loss per hour
    demo.update_customer(customer.id, own_loss_per_outage_hour=1_000)
    demo.customer_report(customer.id)
    assert len(runs) == 1   # only the customer's own scope


def test_nothing_to_prepare_without_dependence():
    svc = make_service(Settings(backend="memory", user_name="tester"))
    assert svc.prepare_figures() == []


def test_the_preparer_waits_for_the_last_change():
    from riskmesh.presentation.prepare import Preparer
    calls, ready = [], threading.Event()

    def prepare(workspace):
        calls.append(workspace)
        ready.set()
    p = Preparer(prepare, delay=0.2)
    try:
        for _ in range(5):
            p.soon("w")
        assert ready.wait(5)
        time.sleep(0.3)
        assert calls == ["w"]
    finally:
        p.close()


def test_a_server_prepares_unless_switched_off(tmp_path):
    path = tmp_path / "riskmesh.toml"
    path.write_text("[analysis]\n", encoding="utf-8")
    assert load_settings(path).prepare
    path.write_text("[analysis]\nprepare = false\n", encoding="utf-8")
    assert not load_settings(path).prepare
    path.write_text('[analysis]\nprepare = "sometimes"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"analysis\.prepare"):
        load_settings(path)
    assert not Settings().prepare   # embedded (tests, scripts): only when asked


def test_the_api_prepares_after_changes(demo):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from riskmesh.presentation import api, prepare

    calls = []
    original = prepare.Preparer.soon

    def soon(self, workspace, delay=-1.0):
        calls.append((workspace, delay))
    prepare.Preparer.soon = soon
    try:
        with TestClient(api.create_app(demo, Settings(backend="memory", prepare=True))) as client:
            assert client.get("/api/analysis/calculation").json()["prepare"] is True
            assert client.post("/api/analysis/prepare").status_code == 202
            assert calls[-1][1] == 0.0
            before = len(calls)
            client.post("/api/simulations/tail", params={"n_trials": 1000})   # a calculation: no change
            assert len(calls) == before
            assert client.post("/api/business-units", json={"name": "New unit"}).status_code < 400
            assert len(calls) == before + 1 and calls[-1][1] == -1.0
            client.post("/api/business-units", json={})   # refused: nothing changed
            assert len(calls) == before + 1
    finally:
        prepare.Preparer.soon = original
    with TestClient(api.create_app(demo, Settings(backend="memory"))) as client:
        assert client.post("/api/analysis/prepare").json() == {"preparing": False}
