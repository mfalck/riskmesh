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


def test_period_facts_have_the_same_fields_as_before():
    """They are hashed field by field: a new field would make every closed period look changed."""
    assert sorted(PeriodFact.field_names()) == [
        "actual_loss", "business_unit_id", "category", "control_effectiveness", "controls", "created_at",
        "eal_inherent", "eal_residual", "entity_id", "events", "high_risk_count", "id", "impact_inherent",
        "impact_residual", "level", "likelihood_inherent", "likelihood_residual", "name", "p50", "p90",
        "p99", "p99_inherent", "period_end", "period_key", "risk_count", "score_inherent", "score_residual",
        "tvar99", "updated_at",
    ]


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
    for name, value in (("BLOCK_YEARS", 2_000), ("STAGES", (3,)), ("TARGET", 100.0), ("CONTROL_BLOCKS", 2)):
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
        demo._start_closing_job("another process")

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
    with pytest.raises(PreparationStopped):
        demo.prepare_closing(stop=lambda: len(steps) >= 3, report_progress=lambda n, what: steps.append((n, what)))
    assert steps == [(n, "checking against the analytic engine") for n in (1, 2, 3)]
    assert demo.prepare_closing(report_progress=lambda n, what: steps.append((n, what)))
    assert steps[-1] == (2 * (2 + 3), "simulating")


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
    monkeypatch.setattr(closing, "TARGET", 1e-6)
    run = demo.prepare_closing()
    figures = [u["id"] for u in run.report["closing"]["uncertain"]]
    assert "residual:total:p99" in figures and "inherent:total:p99" in figures
    return demo, run, figures


def test_uncertain_figures_stop_the_closing(uncertain):
    svc, run, figures = uncertain
    assert [u["id"] for u in svc.closing_status()["uncertain"]] == figures
    with pytest.raises(UncertainFigures, match=r"P99 of Total before controls: .* \+/- ") as e:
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
    assert [f["id"] for f in accepted["figures"]] == figures and accepted["figures"][0]["standard_error"] > 0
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
    assert report["closing"]["control"]["checks"] and report["residual"]["total"]["standard_error"]["p99"] > 0
    assert demo.reproduce_run(run.id)["reproducible"] is True
    monkeypatch.setattr(risk_model, "ENGINE_VERSION", "monte_carlo-test")
    result = demo.reproduce_run(run.id)
    assert result["reproducible"] is None and "monte_carlo_version" in result["message"]
    change(demo)
    assert "data has changed" in demo.reproduce_run(run.id)["message"]


def test_the_job_is_in_backups(demo, tmp_path):
    run = demo.prepare_closing()
    other = RiskService(MemoryRepository())
    other.restore_data(demo.backup_data())
    assert other.closing_status()["state"] == "ready" and other.closing_run().id == run.id


# -- API ------------------------------------------------------------------------------------------------------

def api(auth="none"):
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    return svc, create_app(svc, Settings(backend="memory", auth_mode=auth))


def wait_for(client, *states, **kw):
    for _ in range(600):
        status = client.get("/api/periods/2026-11/preparation", **kw).json()
        if status["state"] in states:
            return status
        time.sleep(0.05)
    raise AssertionError(status)


def test_the_api_prepares_in_the_background_and_then_closes(monkeypatch):
    svc, app = api()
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
            r = c.post("/api/periods/2026-11/prepare", headers={"X-User-Id": "ada"})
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
    svc, app = api()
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
        monkeypatch.setattr(closing, "TARGET", 1e-6)
        c.post("/api/periods/2026-11/prepare")
        status = wait_for(c, "ready")
        r = c.post("/api/periods/2026-11/close", json={})
        assert r.status_code == 409 and "P99 of Total" in r.json()["detail"]
        accept = {"run_id": status["run"]["id"], "figures": [u["id"] for u in status["uncertain"]], "reason": REASON}
        for bad in ({"reason": "short"}, {"reason": None}, {"figures": None}, {"extra": 1}):
            assert c.post("/api/periods/2026-11/close", json={"accept": {**accept, **bad}}).status_code == 422
        assert c.post("/api/periods/2026-11/close", json={"accept": {**accept, "figures": []}}).status_code == 409
        assert c.post("/api/periods/2026-11/close", json={"accept": accept}, headers={"X-User-Id": "ada"}).json()[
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
    real = closing.risk_model.run_simulation

    def slow(*args, **kw):
        entered.set()
        time.sleep(0.2)
        return real(*args, **kw)

    monkeypatch.setattr(closing, "STAGES", (1_000,))  # minutes of work
    monkeypatch.setattr(closing.risk_model, "run_simulation", slow)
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
        assert svc.repo.get(ClosingJob, JOB_ID).status == "failed"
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

    monkeypatch.setattr(closing, "TARGET", 1e-6)
    code, out, err = run("close", "2026-11")
    assert code == 1 and "P99 of Total after controls" in out and "--accept 2" in out
    assert run("close", "2026-11", "--accept", "1", "--reason", REASON)[0] == 1   # another calculation
    assert run("close", "2026-11", "--reason", REASON)[0] == 1
    assert run("close", "2026-11", "--accept", "2")[0] == 1                       # no reason
    assert "2026-11" not in run("list")[1]
    code, out, _ = run("close", "2026-11", "--accept", "2", "--reason", REASON)
    assert code == 0 and "Closed 2026-11" in out
    assert run("close", "2026-11")[0] == 1
