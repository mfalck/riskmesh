"""Preparing and closing a period: the run, the job, accepted figures - on every backend."""

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.domain import closing, risk_model
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.domain.models import AnalysisRun, AuditEntry, ClosingJob, PeriodFact
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.services.closing import JOB_ID, STALE_SECONDS, PreparationStopped, UncertainFigures
from riskmesh.services.demo import seed_demo
from riskmesh.storage import JsonRepository, MemoryRepository
from riskmesh.storage.sql_store import SqlRepository

REQUIRED = closing.MUST_ACCEPT  # the released ones: conftest.py turns them off for the quick method
REASON = "Accepted by the risk committee on 1 December"


@pytest.fixture
def demo(svc):
    seed_demo(svc)
    return svc


def runs(svc):
    return [r for r in svc.repo.list(AnalysisRun) if r.engine == "closing"]


def change(svc):
    svc.update_risk(svc.list_risks()[0].id, frequency={"type": "poisson", "rate": 7.0})


def during(monkeypatch, action):
    """Does something in the middle of the calculation."""
    real = closing.simulate

    def simulate(*args, **kw):
        action()
        return real(*args, **kw)

    monkeypatch.setattr(closing, "simulate", simulate)


# -- prepare and close ----------------------------------------------------------------------------

def test_a_prepared_run_is_used_and_not_calculated_again(demo, monkeypatch):
    assert demo.closing_status()["state"] == "missing"
    run = demo.prepare_closing()
    status = demo.closing_status()
    assert status["state"] == "ready" and status["run"]["id"] == run.id and status["job"]["error"] is None
    assert demo.list_periods() == [] and demo.period_facts() == []
    monkeypatch.setattr(closing, "calculate", lambda *a, **k: pytest.fail("calculated again"))
    assert demo.prepare_closing().id == run.id
    for key in ("2026-10", "2026-11"):
        assert demo.close_period(key, "board", prepare=False).run_id == run.id
    total = demo.period_facts("2026-11", "total")[0]
    figures = run.report["residual"]["total"]
    assert (total.p50, total.p90, total.p99, total.tvar99) == tuple(figures[f] for f in ("p50", "p90", "p99", "tvar99"))
    assert total.p99_inherent == run.report["inherent"]["total"]["p99"]
    assert total.eal_residual == pytest.approx(sum(f.eal_residual for f in demo.period_facts("2026-11", "risk")))
    assert demo.verify_audit()["ok"] and len(runs(demo)) == 1
    assert demo.period_accuracy() == []


def test_nothing_is_closed_without_a_run_that_fits(demo, monkeypatch):
    with pytest.raises(ConflictError, match="not been prepared"):
        demo.close_period("2026-11", prepare=False)
    demo.prepare_closing()
    change(demo)
    assert demo.closing_status()["state"] == "missing"
    with pytest.raises(ConflictError, match="something has changed"):
        demo.close_period("2026-11", prepare=False)
    assert demo.list_periods() == [] and demo.period_facts() == []
    first = demo.prepare_closing()
    monkeypatch.setattr(closing, "versions", lambda: {"python": "9", "numpy": "9", "scipy": "9"})
    with pytest.raises(ConflictError, match="package versions"):
        demo.close_period("2026-11", prepare=False)
    assert demo.prepare_closing().id != first.id
    assert demo.close_period("2026-11", prepare=False).status == "closed"


def test_the_check_and_the_frozen_figures_are_one_write(demo, monkeypatch):
    """Otherwise another process could change the data between them."""
    demo.prepare_closing()
    depth = []
    for name in ("closing_run", "_build_facts", "_store_period"):
        real = getattr(demo, name)
        monkeypatch.setattr(demo, name, lambda *a, _real=real, **k: (depth.append(demo._tx_depth), _real(*a, **k))[1])
    demo.close_period("2026-11", prepare=False)
    assert depth == [1, 1, 1]


def test_a_failed_closing_leaves_nothing(demo, monkeypatch):
    demo.prepare_closing()
    before = len(demo.repo.list(AuditEntry))
    monkeypatch.setattr(demo, "_store_period", lambda *a: (_ for _ in ()).throw(RuntimeError("stopped")))
    with pytest.raises(RuntimeError):
        demo.close_period("2026-11", prepare=False)
    assert demo.period_facts() == [] and len(demo.repo.list(AuditEntry)) == before and demo.verify_audit()["ok"]


def test_without_risks_there_is_nothing_to_close(svc):
    with pytest.raises(ValidationError, match="no risks"):
        svc.close_period("2026-11")


def test_a_closed_period_is_refused_before_a_long_calculation(demo, monkeypatch):
    demo.close_period("2026-11")
    change(demo)
    monkeypatch.setattr(closing, "calculate", lambda *a, **k: pytest.fail("calculated"))
    with pytest.raises(ConflictError, match="already closed"):
        demo.close_period("2026-11")


def test_period_facts_keep_the_hash_they_were_given():
    """
    They are hashed field by field: a new field would make every closed period look changed, unless the
    hash leaves it out (as `superseded`, set when a period is reopened, and the figures after insurance where
    a period has none, as those closed before closing-4).
    """
    assert sorted(PeriodFact.field_names()) == [
        "actual_loss", "business_unit_id", "category", "control_effectiveness", "controls", "created_at",
        "eal_inherent", "eal_net", "eal_residual", "entity_id", "events", "high_risk_count", "id", "impact_inherent",
        "impact_residual", "level", "likelihood_inherent", "likelihood_residual", "name", "p50", "p90",
        "p99", "p99_inherent", "p99_net", "period_end", "period_key", "premium", "risk_count", "score_inherent",
        "score_residual", "superseded", "tvar99", "tvar99_net", "updated_at",
    ]
    from riskmesh.services.reporting import _facts_hash
    fact = PeriodFact(period_key="2026", period_end="2026-12-31", level="total", eal_residual=1.0)
    plain = _facts_hash([fact])
    assert plain == "dabb9b177b1f7beda84b261e5b470956b2f8b2e0b3281fe451d4aab18561ad39"  # from closing-3
    fact.superseded = 2
    assert _facts_hash([fact]) == plain
    for field in ("eal_net", "p99_net", "tvar99_net", "premium"):  # where there is a figure, it is covered: also a 0
        assert _facts_hash([PeriodFact(period_key="2026", period_end="2026-12-31", level="total", eal_residual=1.0,
                                       **{field: 0.0})]) != plain


# -- the job ------------------------------------------------------------------------------------------

def test_only_one_prepares_at_a_time(demo, monkeypatch):
    seen = []

    def second():
        with pytest.raises(ConflictError, match="already being prepared"):
            demo.prepare_closing()
        seen.append(demo.closing_status())

    during(monkeypatch, second)
    demo.prepare_closing()
    assert seen[0]["state"] == "running" and seen[0]["job"]["least"] == 2 * (2 + 3)
    assert demo.closing_status()["state"] == "ready" and len(runs(demo)) == 1


def test_data_that_changes_meanwhile_gives_no_run(demo, monkeypatch):
    during(monkeypatch, lambda: change(demo))
    with pytest.raises(ConflictError, match="data was changed"):
        demo.prepare_closing()
    assert runs(demo) == [] and "data was changed" in demo.closing_status()["job"]["error"]
    monkeypatch.undo()
    for name, value in (("BLOCK_YEARS", 2_000), ("STAGES", (3,)), ("MUST_ACCEPT", ()), ("CONTROL_BLOCKS", 2)):
        monkeypatch.setattr(closing, name, value)
    assert demo.prepare_closing() and demo.closing_status()["state"] == "ready"


def test_a_stopped_process_can_be_taken_over_and_stores_nothing_afterwards(demo, monkeypatch):
    """The first process is slow rather than dead: it must not store its run when it wakes up."""
    taken_over = []

    def silence_and_take_over():
        if taken_over:
            return
        job = demo.repo.get(ClosingJob, JOB_ID)
        job.seen_at = (datetime.now(timezone.utc) - timedelta(seconds=STALE_SECONDS + 1)).isoformat()
        demo.repo.save(job)
        assert demo.closing_status()["state"] == "interrupted"
        taken_over.append(True)
        demo._start_closing_job("another process", "prepare", None)

    during(monkeypatch, silence_and_take_over)
    with pytest.raises(ConflictError, match="taken over"):
        demo.prepare_closing()
    assert runs(demo) == []
    job = demo.repo.get(ClosingJob, JOB_ID)
    assert job.token == "another process" and job.status == "running"  # the old one did not end it


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError, PreparationStopped])
def test_a_failed_or_stopped_calculation_can_be_started_again_at_once(demo, monkeypatch, error):
    def fail(*args, **kw):
        raise error("x" * 5_000)

    real = closing.simulate
    monkeypatch.setattr(closing, "simulate", fail)
    with pytest.raises(error):
        demo.prepare_closing()
    status = demo.closing_status()
    assert status["state"] == "failed" and len(status["job"]["error"]) == 2_000
    monkeypatch.setattr(closing, "simulate", real)
    assert demo.prepare_closing()


def test_it_stops_when_asked_to_and_reports_how_far_it_is(demo):
    steps = []

    def report(n, what):  # on a slow machine, there are also signs of life without a new block
        if n > (steps[-1][0] if steps else 0):
            steps.append((n, what))

    with pytest.raises(PreparationStopped):
        demo.prepare_closing(stop=lambda: len(steps) >= 3, report_progress=report)
    assert steps == [(n, "checking against the analytic engine") for n in (1, 2, 3)]
    steps.clear()
    assert demo.prepare_closing(report_progress=report)
    assert [n for n, _ in steps] == list(range(1, 2 * (2 + 3) + 1)) and steps[-1][1] == "simulating"


def test_disagreeing_engines_stop_everything(demo, monkeypatch):
    real = closing.analytic.analyse

    def wrong(*args, **kw):
        report = real(*args, **kw)
        report["total"]["p90"] *= 3
        return report

    monkeypatch.setattr(closing.analytic, "analyse", wrong)
    for accept in (None, {"run_id": "x", "figures": ["residual:total:p90"], "reason": REASON}):
        with pytest.raises(closing.ControlError, match="P90 of Total"):
            demo.close_period("2026-11", accept=accept)
    assert runs(demo) == [] and demo.list_periods() == [] and "P90 of Total" in demo.closing_status()["job"]["error"]


def test_two_processes_on_one_database(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'data.db'}"
    one, two = (RiskService(SqlRepository(url), actor=name) for name in ("ada", "bo"))
    seed_demo(one)
    real, entered, go = closing.simulate, threading.Event(), threading.Event()

    def slow(*args, **kw):
        entered.set()
        assert go.wait(60)
        return real(*args, **kw)

    monkeypatch.setattr(closing, "simulate", slow)
    result = []
    worker = threading.Thread(target=lambda: result.append(one.prepare_closing()))
    worker.start()
    try:
        assert entered.wait(60)
        assert two.closing_status()["state"] == "running" and two.closing_status()["job"]["started_by"] == "ada"
        with pytest.raises(ConflictError, match="started by ada"):
            two.prepare_closing()
        two.create_person("Bo", "Auditor")  # others can write while it calculates
    finally:
        go.set()
        worker.join(60)
    assert two.closing_run().id == result[0].id
    assert two.close_period("2026-11", prepare=False).run_id == result[0].id
    assert one.verify_audit()["ok"]
    for svc in (one, two):
        svc.repo.close()


# -- uncertain figures ------------------------------------------------------------------------------------

@pytest.fixture
def uncertain(demo, monkeypatch):
    monkeypatch.setattr(closing, "MUST_ACCEPT", REQUIRED)
    monkeypatch.setattr(closing, "TARGET", 1e-6)
    run = demo.prepare_closing()
    figures = [u["id"] for u in run.report["closing"]["uncertain"]]
    assert "residual:total:p99" in figures and "inherent:total:p99" in figures
    return demo, run, figures


def test_uncertain_figures_stop_the_closing(uncertain):
    svc, run, figures = uncertain
    assert [u["id"] for u in svc.closing_status()["uncertain"]] == figures
    with pytest.raises(UncertainFigures, match=r"P99 of Total before controls: .*\(99\.9% interval: ") as e:
        svc.close_period("2026-11")
    assert e.value.run_id == run.id and [f["id"] for f in e.value.figures] == figures
    assert svc.list_periods() == [] and svc.period_facts() == []


def test_only_exactly_these_figures_can_be_accepted_with_a_reason(uncertain):
    svc, run, figures = uncertain
    good = {"run_id": run.id, "figures": figures, "reason": REASON}
    for bad, error in (({"figures": figures[1:]}, ConflictError), ({"figures": [*figures, "residual:unit:x:p99"]}, ConflictError),
                       ({"figures": []}, ConflictError), ({"run_id": "another"}, ConflictError),
                       ({"run_id": None}, ConflictError), ({"reason": "  ok     "}, ValidationError),
                       ({"reason": None}, ValidationError)):
        with pytest.raises(error):
            svc.close_period("2026-11", accept={**good, **bad})
    change(svc)  # what was accepted was another calculation
    with pytest.raises(ConflictError, match="not those of the current calculation"):
        svc.close_period("2026-11", accept=good)
    assert svc.list_periods() == []


def test_what_was_accepted_is_recorded(uncertain):
    svc, run, figures = uncertain
    with svc.context(actor="ada"):
        period = svc.close_period("2026-11", accept={"run_id": run.id, "figures": list(reversed(figures)),
                                                     "reason": f"  {REASON}  "})
    stored = svc.repo.get(AnalysisRun, period.run_id)
    (accepted,) = stored.report["closing"]["accepted"]
    assert (accepted["period"], accepted["by"], accepted["reason"]) == ("2026-11", "ada", REASON)
    assert [f["id"] for f in accepted["figures"]] == figures and accepted["figures"][0]["high"] > 0
    entry = next(e for e in svc.list_audit(limit=10) if e.action == "ACCEPT")
    assert entry.user_id == "ada" and REASON in entry.details and "P99 of Total" in entry.details
    assert svc.verify_audit()["ok"]
    # each period needs its own acceptance, also of the same run
    with pytest.raises(UncertainFigures):
        svc.close_period("2026-10")
    # it is not a result, so the run can still be reproduced
    assert svc.reproduce_run(run.id)["reproducible"] is True


def test_without_uncertain_figures_nothing_can_be_accepted(demo):
    run = demo.prepare_closing()
    with pytest.raises(ConflictError):
        demo.close_period("2026-11", accept={"run_id": run.id, "figures": ["residual:total:p99"], "reason": REASON})
    period = demo.close_period("2026-11", accept={"run_id": run.id, "figures": [], "reason": ""})
    assert "accepted" not in demo.repo.get(AnalysisRun, period.run_id).report["closing"]


# -- the run register --------------------------------------------------------------------------------------

def test_closing_runs_in_the_register(demo, monkeypatch):
    run = demo.prepare_closing()
    assert demo.list_runs()[0]["engine"] == "closing" and not demo.list_runs()[0]["stale"]
    report = demo.get_run(run.id)
    assert report["closing"]["control"]["checks"] and report["residual"]["total"]["interval"]["p99"][1] > 0
    assert demo.reproduce_run(run.id)["reproducible"] is True
    real = risk_model.ENGINE_VERSION
    monkeypatch.setattr(risk_model, "ENGINE_VERSION", "monte_carlo-test")
    result = demo.reproduce_run(run.id)
    assert result["reproducible"] is None and "monte_carlo_version" in result["message"]
    monkeypatch.setattr(risk_model, "ENGINE_VERSION", real)
    change(demo)
    # the run kept what it was calculated from: it is recalculated from that, whatever has changed since
    result = demo.reproduce_run(run.id)
    assert result["reproducible"] is True and "from the inputs the run kept" in result["message"]
    assert demo.list_runs()[0]["inputs_kept"] is True
    # a run made before the inputs were kept cannot be recalculated after a change
    old = demo.repo.get(AnalysisRun, run.id)
    old.inputs = None
    demo.repo.save(old)
    assert "data has changed" in demo.reproduce_run(run.id)["message"]


def test_the_job_is_in_backups(demo, tmp_path):
    run = demo.prepare_closing()
    other = RiskService(MemoryRepository())
    other.restore_data(demo.backup_data())
    assert other.closing_status()["state"] == "ready" and other.closing_run().id == run.id


# -- API ------------------------------------------------------------------------------------------------------

def api(auth="none", **extra):
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc, create_app(svc, Settings(backend="memory", auth_mode=auth, **extra))


def wait_for(client, *states, **kw):
    for _ in range(600):
        status = client.get("/api/periods/2026-11/preparation", **kw).json()
        if status["state"] in states:
            return status
        time.sleep(0.05)
    raise AssertionError(status)


def test_the_api_prepares_in_the_background_and_then_closes(monkeypatch):
    svc, app = api(user_name="ada")   # without login, [user] name is who acts
    real, entered, go = closing.simulate, threading.Event(), threading.Event()

    def slow(*args, **kw):
        entered.set()
        assert go.wait(60)
        return real(*args, **kw)

    monkeypatch.setattr(closing, "simulate", slow)
    with TestClient(app) as c:
        try:
            r = c.post("/api/periods/2026-11/close", json={})
            assert r.status_code == 409 and "Prepare the closing first" in r.json()["detail"]
            r = c.post("/api/periods/2026-11/prepare")
            assert r.status_code == 202 and r.json()["state"] == "running"  # at once, not only when it has begun
            assert r.json()["job"]["started_by"] == "ada"
            assert entered.wait(60)
            # other requests, also a write, are answered meanwhile, but it is not started twice
            assert c.post("/api/persons", json={"name": "Bo", "title": "Auditor"}).status_code == 201
            assert c.post("/api/periods/2026-11/prepare").status_code == 409
            assert c.post("/api/periods/2026-11/close", json={}).status_code == 409
        finally:
            go.set()
        status = wait_for(c, "ready")
        assert svc.closing_run().created_by == "ada"
        assert c.post("/api/periods/2026-12/prepare").json()["run"]["id"] == status["run"]["id"]
        period = c.post("/api/periods/2026-11/close", json={"note": "board"}).json()
        assert period["status"] == "closed" and period["run_id"] == status["run"]["id"] and period["note"] == "board"
        assert c.post("/api/periods/2026-11/prepare").status_code == 409  # already closed
        assert c.post("/api/periods/never/prepare").status_code == 422


def test_the_api_shows_errors_and_uncertain_figures(monkeypatch):
    svc, app = api(user_name="ada")
    real = closing.analytic.analyse

    def wrong(*args, **kw):
        report = real(*args, **kw)
        report["total"]["p50"] *= 3
        return report

    with TestClient(app) as c:
        monkeypatch.setattr(closing.analytic, "analyse", wrong)
        assert c.post("/api/periods/2026-11/prepare").status_code == 202
        assert "do not agree" in wait_for(c, "failed")["job"]["error"]
        monkeypatch.setattr(closing.analytic, "analyse", real)
        monkeypatch.setattr(closing, "MUST_ACCEPT", REQUIRED)
        monkeypatch.setattr(closing, "TARGET", 1e-6)
        c.post("/api/periods/2026-11/prepare")
        status = wait_for(c, "ready")
        r = c.post("/api/periods/2026-11/close", json={})
        assert r.status_code == 409 and "P99 of Total" in r.json()["detail"]
        accept = {"run_id": status["run"]["id"], "figures": [u["id"] for u in status["uncertain"]], "reason": REASON}
        for bad in ({"reason": "short"}, {"reason": None}, {"figures": None}, {"extra": 1}):
            assert c.post("/api/periods/2026-11/close", json={"accept": {**accept, **bad}}).status_code == 422
        assert c.post("/api/periods/2026-11/close", json={"accept": {**accept, "figures": []}}).status_code == 409
        assert c.post("/api/periods/2026-11/close", json={"accept": accept}).json()[
            "status"] == "closed"
    assert svc.closing_run().report["closing"]["accepted"][0]["by"] == "ada"


def test_only_administrators_prepare_and_close():
    svc, app = api("local")
    password = "correct horse battery"
    for role in ("viewer", "editor", "admin"):
        svc.create_user(role, role, password)
    with TestClient(app) as c:
        def headers(role):
            token = c.post("/api/auth/login", json={"username": role, "password": password}).json()["token"]
            return {"Authorization": f"Bearer {token}"}

        assert c.get("/api/periods/2026-11/preparation").status_code == 401
        for role in ("viewer", "editor"):
            assert c.post("/api/periods/2026-11/prepare", headers=headers(role)).status_code == 403
            assert c.post("/api/periods/2026-11/close", json={}, headers=headers(role)).status_code == 403
            assert c.get("/api/periods/2026-11/preparation", headers=headers(role)).json()["state"] == "missing"
        admin = headers("admin")
        assert c.post("/api/periods/2026-11/prepare", headers=admin).status_code == 202
        wait_for(c, "ready", headers=admin)
        assert c.post("/api/periods/2026-11/close", json={}, headers=admin).json()["closed_by"] == "admin"


def test_stopping_the_server_stops_the_calculation(monkeypatch):
    svc, app = api()
    entered = threading.Event()
    real = closing.risk_model.simulate_each

    def slow(*args, **kw):
        entered.set()
        time.sleep(0.2)
        return real(*args, **kw)

    monkeypatch.setattr(closing, "STAGES", (1_000,))  # minutes of work
    monkeypatch.setattr(closing.risk_model, "simulate_each", slow)
    started = time.monotonic()
    with TestClient(app) as c:
        c.post("/api/periods/2026-11/prepare")
        assert entered.wait(60)
    assert time.monotonic() - started < 30
    assert svc.repo.get(ClosingJob, JOB_ID).status == "failed" and runs(svc) == []


def test_a_preparation_that_gets_no_place_does_not_block_the_next(monkeypatch):
    from riskmesh.presentation import heavy
    svc, app = api()
    with TestClient(app) as c:
        with monkeypatch.context() as busy:
            busy.setattr(heavy, "MAX_WAITING", 0)
            assert c.post("/api/periods/2026-11/prepare").status_code == 503
        assert svc.repo.get(ClosingJob, JOB_ID) is None  # not even registered
        assert c.post("/api/periods/2026-11/prepare").status_code == 202
        wait_for(c, "ready")


# -- command line ------------------------------------------------------------------------------------------------

def test_the_command_line(tmp_path, capsys, monkeypatch):
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")
    svc = RiskService(JsonRepository(str(tmp_path / "data.json")))
    seed_demo(svc)
    svc.repo.close()

    def run(*args):
        code = main(["--config", str(cfg), "period", *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    code, out, err = run("prepare")
    assert code == 0 and "Ready: run #1, 6,000 simulated years" in out and "can take minutes" in err
    code, out, err = run("close", "2026-10")
    assert code == 0 and "Closed 2026-10" in out and "can take minutes" not in err

    monkeypatch.setattr(closing, "MUST_ACCEPT", REQUIRED)
    monkeypatch.setattr(closing, "TARGET", 1e-6)
    code, out, err = run("close", "2026-11")
    assert code == 1 and "P99 of Total after controls" in out and "--accept 2" in out
    assert run("close", "2026-11", "--accept", "1", "--reason", REASON)[0] == 1   # another calculation
    assert run("close", "2026-11", "--reason", REASON)[0] == 1
    assert run("close", "2026-11", "--accept", "2")[0] == 1                       # no reason
    assert "2026-11" not in run("list")[1]
    code, out, _ = run("close", "2026-11", "--accept", "2", "--reason", REASON)
    assert code == 0 and "Closed 2026-11" in out
    out = run("list")[1]
    assert out.count("[closing-4]") == 2 and out.count("UNCERTAIN FIGURES ACCEPTED") == 1 and REASON in out
    assert "(uncertain)" in run("compare", "2026-10", "2026-11")[1]
    out = run("trend", "--metric", "p99")[1]
    assert "99.9%:" in out and out.count("UNCERTAIN") >= 1
    assert run("close", "2026-11")[0] == 1


# -- the method in reports ------------------------------------------------------------------------------------------

def close_the_old_way(svc, key, version=None, factor=1.0):
    """As before closing-1: frozen figures from a run of the analytic engine (`factor`: its error)."""
    from riskmesh.domain import analytic
    from riskmesh.domain.periods import parse_period
    result = svc.run_analysis(mode="compare", engine="analytic", use_cache=False)
    run = svc.repo.get(AnalysisRun, result["run"]["id"])
    if version:
        run.params["engine_version"] = version
    for figures in [run.report["residual"]["total"], *run.report["residual"]["risks"],
                    *[u["rolled_up"] for u in run.report["residual"]["business_units"]]]:
        figures["p99"] *= factor
    store_as_older(svc, run)
    period_key, kind, start, end = parse_period(key)
    svc._store_period(None, period_key, kind, start, end, run.id, svc._build_facts(period_key, start, end, run.report), None)
    return version or analytic.ENGINE_VERSION


def test_old_periods_are_untouched_and_the_change_of_method_is_separated(demo):
    version = close_the_old_way(demo, "2026-10")
    before = [f.to_dict() for f in demo.period_facts("2026-10")]
    stored = demo.get_period("2026-10").to_dict()

    demo.close_period("2026-11")                      # the same data: only the method changes
    c = demo.compare_periods("2026-10", "2026-11")
    assert (c["method"]["a"], c["method"]["b"], c["method"]["changed"]) == (version, "closing-4", True)
    assert "cannot be separated" not in c["method"]["note"]
    for row in (c["total"], *c["units"], *c["risks"]):
        assert row["p99_split"]["risk"] == pytest.approx(0, abs=1e-6)
        assert row["p99_split"]["method"] == pytest.approx(row["p99"]["change"], abs=1e-6)
    assert all("p99_split" not in row for row in c["categories"])

    risk = next(r for r in demo.list_risks() if r.name == "Fire at headquarters")
    demo.update_risk(risk.id, frequency={"type": "bernoulli", "p": 0.5}, residual_frequency={"type": "bernoulli", "p": 0.5})
    demo.close_period("2026-12")
    total = demo.compare_periods("2026-10", "2026-12")["total"]
    assert total["p99_split"]["risk"] > 0
    assert sum(total["p99_split"].values()) == pytest.approx(total["p99"]["change"])
    backwards = demo.compare_periods("2026-12", "2026-10")["total"]["p99_split"]
    assert backwards["risk"] == pytest.approx(-total["p99_split"]["risk"])
    assert backwards["method"] == pytest.approx(-total["p99_split"]["method"])

    same = demo.compare_periods("2026-11", "2026-12")
    assert same["method"] == {"a": "closing-4", "b": "closing-4", "changed": False, "note": None}
    assert "p99_split" not in same["total"]

    assert [f.to_dict() for f in demo.period_facts("2026-10")] == before
    assert demo.get_period("2026-10").to_dict() == stored and demo.verify_audit()["ok"]


def test_errors_corrected_since_are_mentioned(demo):
    close_the_old_way(demo, "2026-10", "analytic-2", factor=0.9)
    demo.close_period("2026-11")
    c = demo.compare_periods("2026-10", "2026-11")
    assert c["method"]["a"] == "analytic-2" and "cannot be separated" in c["method"]["note"]
    assert c["total"]["p99_split"]["risk"] > 0  # nothing has changed but the correction


def test_a_missing_run_is_no_problem(demo):
    demo.close_period("2026-10")
    close_the_old_way(demo, "2026-11")
    demo.repo.delete(AnalysisRun, demo.get_period("2026-11").run_id)
    c = demo.compare_periods("2026-10", "2026-11")
    assert c["method"]["b"] is None and "not stored" in c["method"]["note"] and c["total"]["p99_split"] is None
    assert [r["method"] for r in demo.trend("p99")] == ["closing-4", None]
    assert demo.trend("p99")[1]["uncertain"] is None


def test_uncertain_figures_are_marked_everywhere(uncertain):
    from riskmesh.services.reporting import facts_to_csv
    svc, run, figures = uncertain
    close_the_old_way(svc, "2026-10")
    with svc.context(actor="ada"):
        svc.close_period("2026-11", accept={"run_id": run.id, "figures": figures, "reason": REASON})
    details = svc.period_details()
    assert details["2026-10"]["accepted"] == [] and details["2026-11"]["accepted"][0]["by"] == "ada"
    for metric in ("p50", "p90", "p99", "tvar99", "p99_inherent"):
        old, new = svc.trend(metric)
        assert old["interval"] is None and old["uncertain"] is None  # not known: never shown as certain
        low, high = new["interval"]  # None: unknown, with so few years
        assert (low is None or low <= new["value"]) and (high is None or new["value"] <= high)
    assert svc.trend("p99")[1]["uncertain"] is svc.trend("p99_inherent")[1]["uncertain"] is True
    assert "uncertain" not in svc.trend("eal_residual")[1]
    assert svc.trend("eal_residual")[1]["method"] == "closing-4"
    c = svc.compare_periods("2026-10", "2026-11")
    assert c["total"]["p99_uncertain"] == {"a": None, "b": True}
    assert all(set(r["p99_uncertain"]) == {"a", "b"} for r in (*c["units"], *c["risks"]))
    facts = svc.period_facts()
    rows = [line.split(",") for line in
            facts_to_csv(facts, details, svc.facts_certainty(facts)).lstrip("\ufeff").split("\r\n")]
    level, period = rows[0].index("level"), rows[0].index("period_key")
    assert rows[0][-8:] == ["method", "p50_uncertain", "p90_uncertain", "p99_uncertain", "tvar99_uncertain",
                            "p99_inherent_uncertain", "p99_net_uncertain", "tvar99_net_uncertain"]
    marked = {(r[period], r[level], r[-5].lower()) for r in rows[1:] if len(r) > 3}
    assert ("2026-11", "total", "true") in marked and ("2026-10", "total", "") in marked
    assert ("2026-11", "category", "") in marked and ("2026-11", "category", "true") not in marked
    assert any(m[:2] == ("2026-11", "risk") and m[2] in ("true", "false") for m in marked)
    with TestClient(create_app(svc, Settings(backend="memory"))) as client:
        period = next(p for p in client.get("/api/periods").json() if p["key"] == "2026-11")
        assert period["method"] == "closing-4" and period["accepted"][0]["reason"] == REASON
        assert period["uncertain_count"] > 0
        assert "tvar99_uncertain" in client.get("/api/reports/facts.csv").text
        (total,) = client.get("/api/periods/2026-11/facts?level=total").json()
        assert total["uncertain"]["p99"] is True and set(total["uncertain"]) == {
            "p50", "p90", "p99", "tvar99", "p99_inherent", "p99_net", "tvar99_net"}
        old = client.get("/api/periods/2026-10/facts?level=total").json()[0]
        assert set(old["uncertain"].values()) == {None}
        status = client.get("/api/periods/2026-12/preparation").json()
        assert status["also_uncertain"]["count"] >= len(status["also_uncertain"]["figures"]) and status["busy"] is False


def test_closed_again_without_uncertain_figures_is_not_marked(uncertain, monkeypatch):
    svc, run, figures = uncertain
    svc.close_period("2026-11", accept={"run_id": run.id, "figures": figures, "reason": REASON})
    svc.reopen_period("2026-11", "Corrected estimates")
    assert svc.period_details() == {}
    monkeypatch.setattr(closing, "MUST_ACCEPT", ())
    svc.close_period("2026-11")
    assert svc.period_details()["2026-11"]["accepted"] == []


def test_the_reporting_view_has_the_engine(tmp_path):
    from sqlalchemy import text
    svc = RiskService(SqlRepository(f"sqlite:///{tmp_path / 'data.db'}"))
    seed_demo(svc)
    close_the_old_way(svc, "2026-10")
    svc.close_period("2026-11")
    with svc.repo.engine.connect() as conn:
        rows = conn.execute(text("SELECT period, engine FROM v_periods ORDER BY period")).all()
    assert [tuple(r) for r in rows] == [("2026-10", "analytic"), ("2026-11", "closing")]
    svc.repo.close()


# -- periods closed with closing-1 ---------------------------------------------------------------------------------

def make_closing_1(svc, key, figures=None, accepted=None):
    """
    Closes a period and makes it and its run look as closing-1 stored them: no intervals, and a
    standard error for every figure. `figures` changes the figures of the total ({basis: {...}}).
    """
    period = svc.close_period(key)
    run = svc.repo.get(AnalysisRun, period.run_id)
    run.params = {k: v for k, v in run.params.items() if k not in (
        "tvar_target", "tvar_largest", "interval_level", "must_accept", "piece_events")}
    run.params["method"] = run.report["closing"]["method"] = "closing-1"
    run.fingerprint = svc.analysis_fingerprint(run.params)
    for basis in ("inherent", "residual"):
        r = run.report[basis]
        for x in [r["total"], *r["risks"], *(u[k] for u in r["business_units"] for k in ("own", "rolled_up"))]:
            del x["interval"], x["uncertain"]
            x["standard_error"] = dict.fromkeys(("mean", "p50", "p80", "p90", "p95", "p99", "tvar99", "prob_any_loss"), 0.0)
        r["total"].update((figures or {}).get(basis, {}))
    if accepted:
        run.report["closing"]["uncertain"] = accepted
        run.report["closing"]["accepted"] = [{"period": key, "figures": accepted, "reason": REASON, "by": "ada", "at": "x"}]
    store_as_older(svc, run)
    return run


OLD_UNCERTAIN = {"id": "residual:total:p99", "basis": "residual", "level": "total", "entity_id": None, "name": "Total",
                 "figure": "p99", "value": 440_200.0, "standard_error": 70_887.0, "relative_error": 0.161}


def test_closing_1_runs_are_never_used_for_a_closing(demo):
    old = make_closing_1(demo, "2026-10")
    assert demo.closing_run() is None and demo.closing_status()["state"] == "missing"
    with pytest.raises(ConflictError, match="Prepare the closing first"):
        demo.close_period("2026-11", prepare=False)
    new = demo.prepare_closing()
    assert new.id != old.id and new.params["method"] == "closing-4" and old.params["method"] == "closing-1"


def test_closing_1_periods_stay_readable_and_comparable(demo):
    run = make_closing_1(demo, "2026-10", accepted=[OLD_UNCERTAIN])
    facts = [f.to_dict() for f in demo.period_facts("2026-10")]
    stored, period = demo.repo.get(AnalysisRun, run.id).to_dict(), demo.get_period("2026-10").to_dict()
    demo.close_period("2026-11")

    details = demo.period_details()["2026-10"]
    assert details["method"] == "closing-1" and details["uncertain_count"] is None
    rows = {m: demo.trend(m)[0]["uncertain"] for m in ("p50", "p90", "p99", "tvar99", "p99_inherent")}
    # only what was accepted is known: nothing else may look certain
    assert rows == {"p50": None, "p90": None, "p99": True, "tvar99": None, "p99_inherent": None}
    assert demo.trend("p90")[0]["interval"] is None
    c = demo.compare_periods("2026-10", "2026-11")
    assert c["method"]["changed"] and "averages of blocks" in c["method"]["note"]
    assert all(row["p99_split"] is None for row in (c["total"], *c["units"], *c["risks"]))
    assert c["total"]["p99_uncertain"]["a"] is True
    from riskmesh.services.closing import describe_uncertain
    assert describe_uncertain(OLD_UNCERTAIN) == "P99 of Total after controls: 440,200 +/- 70,887 (16.1%)"
    assert demo.get_run(run.id)["closing"]["method"] == "closing-1"
    result = demo.reproduce_run(run.id)
    assert result["reproducible"] is None and "method" in result["message"]

    assert [f.to_dict() for f in demo.period_facts("2026-10")] == facts and demo.verify_audit()["ok"]
    assert demo.repo.get(AnalysisRun, run.id).to_dict() == stored
    assert demo.get_period("2026-10").to_dict() == period


def test_a_stronger_correlation_is_not_shown_as_a_change_of_method(svc):
    unit = svc.create_business_unit("IT")
    a, b = (svc.create_risk(unit.id, n, frequency={"type": "poisson", "rate": 1},
                            impact={"dist": "lognorm_p10_p90", "p10": 1e5, "p90": 1e6}) for n in "AB")
    make_closing_1(svc, "2026-10")
    svc.create_correlation(a.id, b.id, 0.9)  # the analytic engine cannot see this
    svc.close_period("2026-11")
    c = svc.compare_periods("2026-10", "2026-11")
    assert c["total"]["p99"]["change"] > 0 and c["total"]["p99_split"] is None
    assert "cannot be separated from the change in the risk" in c["method"]["note"]
    assert svc.compare_periods("2026-11", "2026-10")["total"]["p99_split"] is None


def test_the_accuracy_report_finds_the_signs_in_closing_1(svc, capsys):
    unit = svc.create_business_unit("IT")
    svc.create_risk(unit.id, "R", frequency={"type": "bernoulli", "p": 0.4}, impact={"dist": "fixed", "value": 1e6})
    n = closing.STAGES[0] * closing.BLOCK_YEARS
    run = make_closing_1(svc, "2026-10", accepted=[OLD_UNCERTAIN], figures={"residual": {
        "p90": 500_000.0, "prob_any_loss": 0.5 + 1 / n,
        "standard_error": {"p90": 166_667.0, "p50": 0.0}}})
    before = run.to_dict()
    facts = [f.to_dict() for f in svc.period_facts()]
    (row,) = svc.period_accuracy()
    assert (row["kind"], row["engine_version"], row["run_found"]) == ("closing-1", "closing-1", True)
    total = next(a for a in row["affected"] if a["level"] == "total")
    signs = {(p["figure"], p["sign"]) for p in total["problems"] if p["basis"] == "residual"}
    # the blocks of P90 differ; P50 is at the jump although its blocks agreed; P99 was accepted
    assert {("p90", "blocks"), ("p50", "jump_at_zero"), ("p99", "accepted")} <= signs
    assert "Not stored" in row["undecided"] and "would delete them" in row["undecided"]
    assert svc.repo.get(AnalysisRun, run.id).to_dict() == before
    assert [f.to_dict() for f in svc.period_facts()] == facts and svc.verify_audit()["ok"]

    from riskmesh.presentation.cli import _period_accuracy
    _period_accuracy(svc)
    out = capsys.readouterr().out
    assert "P90 500,000: the blocks differ (33.3%)" in out and "Do not reopen a period" in out
    assert "next to the jump from 0" in out and "not a guarantee" in out


def test_periods_closed_with_closing_3_are_not_in_the_accuracy_report(demo):
    demo.close_period("2026-11")
    assert demo.period_accuracy() == []


def driven_pair(svc):
    """Two risks of one varying driver, correlated, and a third without a driver."""
    unit = svc.create_business_unit("IT")
    driver = svc.create_driver("Hygiene", uncertainty=2.0)
    a, b, c = (svc.create_risk(unit.id, n, frequency={"type": "poisson", "rate": 1},
                               impact={"dist": "lognorm_p10_p90", "p10": 1e5, "p90": 1e6}) for n in "ABC")
    for r in (a, b):
        svc.create_driver_effect(driver.id, r.id, frequency_sensitivity=1.0)
    svc.create_correlation(a.id, c.id, 0.3)
    return driver, a, b, c


def as_closing_2(svc, key):
    """Closes a period and makes its run look as closing-2 stored it (its figures are not changed)."""
    period = svc.close_period(key)
    run = svc.repo.get(AnalysisRun, period.run_id)
    run.params["method"] = run.report["closing"]["method"] = "closing-2"
    run.params["monte_carlo_version"] = "monte_carlo-2"
    run.fingerprint = svc.analysis_fingerprint(run.params)
    store_as_older(svc, run)
    return run


def test_the_accuracy_report_lists_closing_2_periods_with_drivers_and_correlations(svc, capsys):
    driver, a, b, c = driven_pair(svc)
    run = as_closing_2(svc, "2026-10")
    before, facts = run.to_dict(), [f.to_dict() for f in svc.period_facts()]
    (row,) = svc.period_accuracy()
    assert (row["kind"], row["engine_version"], row["decided"]) == ("driver", "closing-2", True)
    assert [x["name"] for x in row["affected"]] == ["A"]  # B is not correlated, C has no driver
    alone = svc.create_driver("Only C", uncertainty=3.0)
    svc.create_driver_effect(alone.id, c.id, frequency_sensitivity=1.0)
    assert [x["name"] for x in svc.period_accuracy()[0]["affected"]] == ["A"]  # C's driver drives nothing else
    assert row["affected"][0]["problems"][0]["drivers"] == ["Hygiene"]
    assert "may be too low" in row["undecided"] and "would delete them" in row["undecided"]

    from riskmesh.presentation.cli import _period_accuracy
    _period_accuracy(svc)
    out = capsys.readouterr().out
    assert "1 correlated risk(s) with a varying driver" in out and "Do not reopen a period" in out
    assert "correlated, with the varying driver(s) Hygiene" in out

    svc.update_driver(driver.id, uncertainty=1.5)  # changed since: then it cannot be decided
    (row,) = svc.period_accuracy()
    assert row["decided"] is False and "cannot be decided" in row["note"]
    _period_accuracy(svc)
    assert "which had one then cannot be decided" in capsys.readouterr().out
    assert svc.repo.get(AnalysisRun, run.id).to_dict() == before
    assert [f.to_dict() for f in svc.period_facts()] == facts and svc.verify_audit()["ok"]


def test_closing_2_periods_without_drivers_on_correlated_risks_are_not_listed(svc):
    driver, a, b, c = driven_pair(svc)
    svc.delete_correlation(svc.list_correlations()[0].id)
    d = svc.create_risk(c.business_unit_id, "D", frequency={"type": "poisson", "rate": 1},
                        impact={"dist": "fixed", "value": 1e5})
    svc.create_correlation(c.id, d.id, 0.3)  # neither C nor D has a driver
    as_closing_2(svc, "2026-10")
    assert svc.period_accuracy() == []


def test_a_comparison_with_closing_2_says_what_it_did_with_drivers(svc):
    driven_pair(svc)
    as_closing_2(svc, "2026-10")
    svc.close_period("2026-11")
    c = svc.compare_periods("2026-10", "2026-11")
    assert c["method"]["changed"] and "removed the dependence that a shared varying driver gives" in c["method"]["note"]
    assert "averages of blocks" not in c["method"]["note"] and c["total"]["p99_split"] is None


# -- reproducing a closing run -------------------------------------------------------------------------------------------

def test_a_reproduction_changes_nothing_and_its_result_is_kept_in_the_job(demo):
    run = demo.prepare_closing()
    demo.close_period("2026-11")
    before = demo.repo.get(AnalysisRun, run.id).to_dict()
    entries = len(demo.repo.list(AuditEntry))
    assert demo.reproduction_status(run.id)["state"] == "none"
    assert demo.reproduce_run(run.id)["reproducible"] is True
    status = demo.reproduction_status(run.id)
    assert (status["state"], status["reproducible"], status["job"]["purpose"]) == ("done", True, "reproduce")
    assert "exactly the stored result" in status["message"]
    assert demo.repo.get(AnalysisRun, run.id).to_dict() == before and len(demo.repo.list(AnalysisRun)) == 1
    assert len(demo.repo.list(AuditEntry)) == entries
    assert demo.closing_status()["state"] == "ready"  # still about the prepared run

    changed = demo.repo.get(AnalysisRun, run.id)
    changed.report["residual"]["total"]["p99"] += 1
    demo.repo.save(changed)
    assert demo.reproduce_run(run.id)["reproducible"] is False


def test_a_preparation_and_a_reproduction_exclude_each_other(demo, monkeypatch):
    run = demo.prepare_closing()
    tried = []

    def others():
        for other in (lambda: demo.reproduce_run(run.id), lambda: demo.begin_reproduction(run.id),
                      demo.refuse_if_closing_is_busy, lambda: demo._start_closing_job("t", "prepare", None)):
            with pytest.raises(ConflictError, match=r"being recalculated.*try again"):
                other()
        status = demo.closing_status()
        tried.append((status["state"], status["busy"], demo.reproduction_status(run.id)["state"]))

    during(monkeypatch, others)
    assert demo.reproduce_run(run.id)["reproducible"] is True
    assert tried == [("ready", True, "running")] and demo.closing_status()["busy"] is False


@pytest.mark.parametrize("how", ["changed", "stopped", "failed"])
def test_a_reproduction_that_cannot_finish_leaves_no_lock(demo, monkeypatch, how):
    run = demo.prepare_closing()
    before = demo.repo.get(AnalysisRun, run.id).to_dict()
    if how == "changed":  # meanwhile: recalculated from the inputs the run kept, so the change does not matter
        during(monkeypatch, lambda: change(demo))
        result = demo.reproduce_run(run.id)
        assert result["reproducible"] is True and "from the inputs the run kept" in result["message"]
    else:
        stop = (lambda: True) if how == "stopped" else None
        if how == "failed":
            during(monkeypatch, lambda: (_ for _ in ()).throw(RuntimeError("no memory")))
        with pytest.raises((PreparationStopped, RuntimeError)):
            demo.reproduce_closing_run(run.id, stop)
        assert demo.reproduction_status(run.id)["state"] == "failed"
    assert demo.closing_status()["busy"] is False and demo.repo.get(AnalysisRun, run.id).to_dict() == before
    demo.refuse_if_closing_is_busy()


@pytest.mark.parametrize("beat_seconds", [0.0, 1e9])
def test_a_reproduction_can_be_taken_over(demo, monkeypatch, beat_seconds):
    """The first process stops at its next sign of life, or finishes if there are none left."""
    from riskmesh.services import closing as service
    monkeypatch.setattr(service, "BEAT_SECONDS", beat_seconds)
    run = demo.prepare_closing()

    def take_over():
        job = demo.repo.get(ClosingJob, JOB_ID)
        job.seen_at = (datetime.now(timezone.utc) - timedelta(seconds=STALE_SECONDS + 1)).isoformat()
        demo.repo.save(job)
        assert demo.reproduction_status(run.id)["state"] == "interrupted"
        demo._start_closing_job("another process", "prepare", None)

    during(monkeypatch, take_over)
    if beat_seconds == 0.0:
        with pytest.raises(ConflictError, match="taken over"):
            demo.reproduce_run(run.id)
    else:
        demo.reproduce_run(run.id)  # its result is not kept: the job belongs to another process
    job = demo.repo.get(ClosingJob, JOB_ID)
    assert (job.token, job.status, job.purpose) == ("another process", "running", "prepare")


def test_it_is_alive_and_can_be_stopped_during_a_block(demo, monkeypatch):
    """Not only between blocks: a block of a busy portfolio takes minutes."""
    from riskmesh.services import closing as service
    monkeypatch.setattr(service, "BEAT_SECONDS", 0.0)
    beats, asked = [], []
    real = demo._beat_closing_job
    monkeypatch.setattr(demo, "_beat_closing_job", lambda *a: (beats.append(a[1:]), real(*a)))

    def stop():
        asked.append(len(beats))
        return len(asked) > 30

    with pytest.raises(PreparationStopped):
        demo.prepare_closing(stop=stop)
    assert len(beats) >= 29 and {done for done, _ in beats} <= {0, 1}


# -- reproducing over the API ----------------------------------------------------------------------------------------------

PASSWORD = "correct horse battery"


def with_users(**settings):
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    run = svc.prepare_closing()
    tokens = {r: svc.issue_token(svc.create_user(r, r, PASSWORD).id)[0] for r in ("viewer", "editor", "admin")}
    app = create_app(svc, Settings(backend="memory", auth_mode="local", **settings))
    return svc, app, run, {r: {"Authorization": f"Bearer {t}"} for r, t in tokens.items()}


def blocked(monkeypatch):
    real, entered, go = closing.simulate, threading.Event(), threading.Event()

    def slow(*args, **kw):
        entered.set()
        assert go.wait(60)
        return real(*args, **kw)

    monkeypatch.setattr(closing, "simulate", slow)
    return entered, go


def test_only_administrators_reproduce_closing_runs():
    svc, app, run, headers = with_users()
    ordinary = svc.run_analysis(mode="single", engine="analytic")["run"]["id"]
    with TestClient(app) as c:
        for role in ("viewer", "editor"):
            for path in (f"/api/runs/{run.id}/reproduce", f"//api/runs/{run.id}/reproduce",
                         f"/api/runs/{run.id}/reproduce?engine=analytic"):
                assert c.post(path, headers=headers[role]).status_code in (403, 404)
            assert c.post(f"/api/runs/{run.id}/reproduce", headers=headers[role]).status_code == 403
            assert c.post(f"/api/runs/{ordinary}/reproduce", headers=headers[role]).json()["reproducible"] is True
        assert c.post(f"/api/runs/{run.id}/reproduce").status_code == 401
        assert svc.repo.get(ClosingJob, JOB_ID).purpose == "prepare"  # nothing was started or registered
        assert c.post("/api/runs/none/reproduce", headers=headers["viewer"]).status_code == 404
        r = c.post(f"/api/runs/{run.id}/reproduce", headers=headers["admin"])
        assert r.status_code == 202 and r.json()["state"] in ("running", "done")
        for _ in range(600):
            status = c.get(f"/api/runs/{run.id}/reproduction", headers=headers["viewer"]).json()
            if status["state"] == "done":
                break
            time.sleep(0.05)
        assert status["reproducible"] is True and status["job"]["started_by"] == "admin"
        change(svc)
        old = svc.repo.get(AnalysisRun, run.id)
        old.inputs = None  # as a run made before the inputs were kept
        svc.repo.save(old)
        r = c.post(f"/api/runs/{run.id}/reproduce", headers=headers["admin"])
        assert r.status_code == 200 and "data has changed" in r.json()["message"]


def test_the_role_is_checked_behind_a_path_prefix_too():
    from fastapi import FastAPI
    svc, app, run, headers = with_users()
    outer = FastAPI()
    outer.mount("/risk", app)
    c = TestClient(outer)
    assert c.post(f"/risk/api/runs/{run.id}/reproduce", headers=headers["viewer"]).status_code == 403
    c = TestClient(app, root_path="/risk")
    assert c.post(f"/api/runs/{run.id}/reproduce", headers=headers["editor"]).status_code == 403
    assert svc.repo.get(ClosingJob, JOB_ID).purpose == "prepare"


def test_one_heavy_calculation_and_the_others_still_have_their_threads(monkeypatch):
    svc, app, run, headers = with_users()
    with TestClient(app) as c:
        entered, go = blocked(monkeypatch)
        try:
            assert c.post(f"/api/runs/{run.id}/reproduce", headers=headers["admin"]).status_code == 202
            assert entered.wait(60)
            for path in (f"/api/runs/{run.id}/reproduce",):
                r = c.post(path, headers=headers["admin"])
                assert r.status_code == 409 and "Only one such calculation" in r.json()["detail"]
            # both analysis threads are free for others, several times over
            for n in range(4):
                started = time.monotonic()
                r = c.post("/api/simulations", json={"engine": "monte_carlo", "n_trials": 1_000 + n, "seed": 1},
                           headers=headers["editor"])
                assert r.status_code == 200 and time.monotonic() - started < 10
            assert not go.is_set()
        finally:
            go.set()


def test_two_workspaces_do_not_both_calculate(tmp_path, monkeypatch):
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "sql"\nsql_url = "sqlite:///one.db"\n\n'
                   '[workspaces.second]\ntitle = "Second"\nsql_url = "sqlite:///two.db"\n', encoding="utf-8")
    from riskmesh.config import load_settings
    app = create_app(settings=load_settings(str(cfg)))
    spaces = app.state.workspaces
    second = "second"
    assert spaces.default != second
    for wid in (spaces.default, second):
        seed_demo(spaces.service(wid))
    with TestClient(app) as c:
        entered, go = blocked(monkeypatch)
        other = {"X-Workspace": second}
        try:
            assert c.post("/api/periods/2026-11/prepare").status_code == 202
            assert entered.wait(60)
            r = c.post("/api/periods/2026-11/prepare", headers=other)
            assert r.status_code == 503 and "another workspace" in r.json()["detail"] and r.headers["Retry-After"]
            # nothing was registered there, so nothing is left behind
            assert c.get("/api/periods/2026-11/preparation", headers=other).json()["job"] is None
        finally:
            go.set()
        wait_for(c, "ready")
        for _ in range(100):  # the place is free just after the job has ended
            r = c.post("/api/periods/2026-11/prepare", headers=other)
            if r.status_code == 202:
                break
            time.sleep(0.05)
        assert r.status_code == 202
        wait_for(c, "ready", headers=other)


def test_stopping_the_server_stops_a_reproduction_during_a_block(monkeypatch):
    svc, app, run, headers = with_users()
    entered = threading.Event()
    real = closing.risk_model._simulate_years

    def slow(*args, **kw):
        entered.set()
        time.sleep(0.3)
        return real(*args, **kw)

    monkeypatch.setattr(closing.risk_model, "_simulate_years", slow)  # about 40 s in all
    started = time.monotonic()
    with TestClient(app) as c:
        c.post(f"/api/runs/{run.id}/reproduce", headers=headers["admin"])
        assert entered.wait(60)
    assert time.monotonic() - started < 10
    job = svc.repo.get(ClosingJob, JOB_ID)
    assert (job.status, job.purpose, job.done) == ("failed", "reproduce", 0) and "stopped" in job.details


def test_heavy_work_reserves_its_place_before_anything_is_registered():
    from fastapi import HTTPException

    from riskmesh.presentation.heavy import HeavyWork
    heavy, go, log = HeavyWork(lambda: "ada", 1, places=1, full="busy"), threading.Event(), []
    heavy.start(lambda: (lambda: go.wait(30), lambda: log.append("never ran")))
    with pytest.raises(HTTPException, match="busy"):
        heavy.start(lambda: log.append("registered"))
    go.set()
    deadline = time.monotonic() + 10
    while heavy._active and time.monotonic() < deadline:
        time.sleep(0.01)

    def broken():
        raise RuntimeError("cannot be registered")

    with pytest.raises(RuntimeError):
        heavy.start(broken)
    assert log == [] and not heavy._active  # the place is free again
    heavy.close()
    with pytest.raises(RuntimeError):  # no new work after that: what was registered is ended
        heavy.start(lambda: (lambda: None, lambda: log.append("never ran")))
    assert log == ["never ran"] and not heavy._active


def store_as_older(svc, run):
    """
    Saves a run as an older RiskMesh left it. The change is audited, so that verify_audit(), which
    compares every run with its last audited state, sees it as RiskMesh's own.
    """
    from riskmesh.domain import audit
    svc.repo.save(run)
    svc._audit("LABEL", run.kind, run.id, "stored as an older version left it (test)", state=audit.state_hash(run))
