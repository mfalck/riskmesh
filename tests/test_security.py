"""Security boundaries: what a name may call, who may do what, whom the audit log names, the raw archive."""

import asyncio
import base64
import hashlib

import pytest
from scipy import stats

from riskmesh.domain import models as m
from riskmesh.domain import risk_model
from riskmesh.domain.errors import ConflictError, ValidationError
from riskmesh.services import RiskService
from riskmesh.services.core import request_context
from riskmesh.storage import MemoryRepository

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.presentation.api import create_app

FIXED = {"dist": "fixed", "value": 1000}
POISSON = {"type": "poisson", "rate": 1}
FINDINGS = b"Title,Found,Severity\nReal finding,2026-01-10,Critical\n"


class Api:
    """The API with one user of each role."""

    def __init__(self, root_path=""):
        self.svc = RiskService(MemoryRepository())
        self.tokens = {}
        for role in ("viewer", "editor", "admin"):
            user = self.svc.create_user(role, role, "correct horse battery")
            self.tokens[role] = self.svc.issue_token(user.id)[0]
        self.app = create_app(self.svc, Settings(backend="memory", auth_mode="local"))
        self.client = TestClient(self.app, root_path=root_path, raise_server_exceptions=False)

    def call(self, role, method, path, **kw):
        return self.client.request(method, path, headers={"Authorization": f"Bearer {self.tokens[role]}"}, **kw)


@pytest.fixture
def api():
    return Api()


# -- loss distributions ---------------------------------------------------------------------------

BAD_SPECS = [
    {"dist": "describe", "params": {"a": [1, 2, 3]}},        # functions in scipy.stats, not distributions
    {"dist": "test", "params": {"extra_argv": []}},
    {"dist": "rv_continuous", "params": {}},
    {"dist": "__doc__"},
    {"dist": ["gamma"], "params": {}},
    {"dist": "gamma", "params": {"a": [1, 2]}},
    {"dist": "gamma", "params": {"a": float("nan")}},
    {"dist": "gamma", "params": {"a": -1}},
    {"dist": "gamma", "params": {"a": 1, "seed": 5}},
    {"dist": "gamma", "params": {}},
    {"dist": "gamma", "params": [1]},
    {"dist": "expon", "params": {"scale": 0}},
    {"dist": "cauchy", "params": {}},                        # no average, so no expected loss
    {"dist": "fixed", "value": "much"},
    {"dist": "fixed", "value": float("inf")},
    {"dist": "pert", "min": 1, "mode": 2, "max": float("inf")},
    {"dist": "primary_secondary", "primary": FIXED, "probability": 0.5, "secondary": {"dist": "describe"}},
    "gamma",
]


@pytest.mark.parametrize("spec", BAD_SPECS, ids=str)
def test_a_bad_distribution_is_refused_on_every_way_in(spec, monkeypatch):
    for name in ("describe", "test"):
        monkeypatch.setattr(stats, name, lambda *a, **k: pytest.fail("a function of scipy.stats was called"))
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    risk = svc.create_risk(unit.id, "Fine", frequency=POISSON, impact=FIXED)
    for field in ("impact", "residual_impact", "outage_hours", "residual_outage_hours"):
        with pytest.raises(ValidationError):
            svc.create_risk(unit.id, "New", **{"frequency": POISSON, "impact": FIXED, field: spec})
        with pytest.raises(ValidationError):
            svc.update_risk(risk.id, **{field: spec})
        with pytest.raises(ValidationError):
            svc.import_data({"risks": [{**risk.to_dict(), field: spec}]}, replace=False)
    assert [r.impact for r in svc.list_risks()] == [FIXED]


def test_names_are_never_looked_up_outside_the_list(monkeypatch):
    monkeypatch.setattr(stats, "test", lambda *a, **k: pytest.fail("scipy.stats.test was called"))
    with pytest.raises(ValueError):
        risk_model.summarize_distribution("test")
    assert "gamma" in risk_model.SCIPY_DISTRIBUTIONS  # so the bad gammas above test the parameters
    for name in risk_model.SCIPY_DISTRIBUTIONS:
        assert isinstance(getattr(stats, name, None), (stats.rv_continuous, type(None))), name


def test_ordinary_scipy_distributions_still_work():
    for spec in ({"dist": "gamma", "params": {"a": 2, "scale": 1000}}, {"dist": "expon", "params": {"scale": 5}},
                 {"dist": "expon"}, {"dist": "weibull_min", "params": {"c": 1.5, "scale": 100}},
                 {"dist": "lognorm", "params": {"s": 1, "scale": 1000}}, {"dist": "genpareto", "params": {"c": 0.2}}):
        risk_model.check_impact(spec)


@pytest.mark.parametrize("frequency", [{"type": "poisson", "rate": float("inf")}, {"type": "poisson", "rate": "nan"},
                                       {"type": "negbin", "rate": 1, "shape": float("inf")},
                                       {"type": "negbin", "rate": 1, "rate_p90": float("inf")}], ids=str)
def test_a_frequency_must_be_a_finite_number(frequency):
    svc = RiskService(MemoryRepository())
    unit = svc.create_business_unit("IT")
    with pytest.raises(ValidationError):
        svc.create_risk(unit.id, "R", frequency=frequency, impact=FIXED)


def test_a_bad_distribution_that_is_already_stored_is_named_and_can_be_corrected(api):
    unit = api.svc.create_business_unit("IT")
    fine = {"frequency": POISSON, "impact": FIXED}
    for action in ("PATCH", "DELETE"):
        risk = api.svc.create_risk(unit.id, f"Old {action}", **fine)
        stored = api.svc.repo.get(m.Risk, risk.id)
        stored.impact = {"dist": "describe", "params": {"a": [1, 2, 3]}}  # as an earlier version stored it
        api.svc.repo.save(stored)
        for path in ("/api/risks", "/api/dashboard"):
            r = api.call("viewer", "GET", path)  # not left out of the totals, and not an unexplained error
            assert r.status_code == 409 and risk.id in r.json()["detail"] and risk.name in r.json()["detail"]
        assert api.call("editor", "GET", "/api/export").status_code == 200
        body = {"json": {"impact": FIXED}} if action == "PATCH" else {}
        assert api.call("editor", action, f"/api/risks/{risk.id}", **body).status_code in (200, 204)
        assert api.call("viewer", "GET", "/api/dashboard").status_code == 200


# -- roles ----------------------------------------------------------------------------------------

READS_WITH_POST = {"/api/simulations", "/api/simulations/compare", "/api/simulations/tail", "/api/drivers/what-if",
                   "/api/simulations/bounds", "/api/simulations/sensitivity",
                   "/api/simulations/uncertainty", "/api/simulations/value-of-information", "/api/model-card", "/api/scenarios/try", "/api/analysis/prepare",
                   "/api/simulations/reverse-stress", "/api/common-causes", "/api/expert-weights",
                   "/api/runs/{run_id}/reproduce"}
ADMIN = {("POST", "/api/periods/{key}/close"), ("POST", "/api/periods/{key}/reopen"),
         ("POST", "/api/audit-log/anchor"), ("POST", "/api/vulnerabilities/rebuild"),
         ("POST", "/api/customer-releases/{release_id}/release"), ("POST", "/api/customer-releases/{release_id}/withdraw"),
         ("GET", "/api/customers/{customer_id}/tokens"), ("POST", "/api/customers/{customer_id}/tokens"),
         ("DELETE", "/api/customer-tokens/{token_id}")}
CUSTOMERS_OWN = ("/api/customer-report", "/api/customer-report.html", "/api/customer-report.docx")


def expected_role(method, path):
    """The policy written a second time, independently of the code."""
    if path.startswith(("/api/users", "/api/tokens")) or (method, path) in ADMIN:
        return "admin"
    return "viewer" if method == "GET" or path in READS_WITH_POST else "editor"


@pytest.mark.parametrize("root_path", ["", "/risk"])
def test_every_operation_refuses_lower_roles(root_path):
    api = Api(root_path)
    checked = 0
    for path, operations in api.app.openapi()["paths"].items():
        if not path.startswith("/api/") or path.startswith("/api/auth/"):
            continue
        for method in (o.upper() for o in operations):
            url = path.replace("{", "").replace("}", "")  # the role is checked before anything is looked up
            need = expected_role(method, path)
            assert api.client.request(method, url).status_code == 401, (method, path)
            if path in CUSTOMERS_OWN:   # only for a customer's token (test_customer_access.py): no user's role opens it
                assert {api.call(r, method, url).status_code for r in m.ROLES} == {401}, path
                continue
            for role in ("viewer", "editor"):
                if m.ROLES.index(role) < m.ROLES.index(need):
                    assert api.call(role, method, url).status_code == 403, (role, method, path)
            if method == "GET":
                assert (api.call("viewer", method, url).status_code == 403) == (need == "admin"), path
            checked += 1
    assert checked > 180
    assert len(api.svc.list_users()) == 3


def test_a_reading_role_may_run_analyses(api):
    for path in READS_WITH_POST:
        assert api.call("viewer", "POST", path.replace("{run_id}", "x"), json={}).status_code != 403, path


@pytest.mark.parametrize("root_path", ["", "/risk"])
@pytest.mark.parametrize("value", ["true", "True", "1", "yes", "on", "t", "y"])
def test_only_an_admin_can_replace_whatever_it_is_spelled(value, root_path):
    api = Api(root_path)
    api.svc.create_business_unit("Keep")
    book, data = api.svc.export_excel(), api.svc.export_data()
    api.svc.create_business_unit("Not in the file")
    for query in (f"replace={value}", f"replace=false&replace={value}"):
        assert api.call("editor", "POST", f"/api/import.xlsx?{query}", content=book).status_code == 403
        assert api.call("editor", "POST", f"/api/import?{query}", json=data).status_code == 403
    assert api.call("editor", "POST", "/api/import", json=data).status_code == 403  # JSON replaces by default
    assert len(api.svc.list_business_units()) == 2
    assert api.call("editor", "POST", "/api/import.xlsx", content=book).status_code == 200
    assert api.call("editor", "POST", "/api/import?replace=0", json=data).status_code == 200
    assert len(api.svc.list_business_units()) == 2
    assert api.call("admin", "POST", f"/api/import.xlsx?replace={value}", content=book).status_code == 200
    assert len(api.svc.list_business_units()) == 1


# -- whom the audit log names -----------------------------------------------------------------------

def test_a_request_that_waits_keeps_its_own_user_and_reason(api):
    """The upload waits for the file while someone else's request runs from start to end."""
    async def scenario():
        started, go_on = asyncio.Event(), asyncio.Event()

        async def request(method, path, role, reason, parts, query=b""):
            async def body():
                for part in parts:
                    if part is None:
                        started.set()
                        await go_on.wait()
                    else:
                        yield part
            source, status = body(), []

            async def receive():
                try:
                    return {"type": "http.request", "body": await source.__anext__(), "more_body": True}
                except StopAsyncIteration:
                    return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                if message["type"] == "http.response.start":
                    status.append(message["status"])

            headers = [(b"authorization", f"Bearer {api.tokens[role]}".encode()), (b"x-change-reason", reason)]
            await api.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
                           "path": path, "raw_path": path.encode(), "query_string": query, "headers": headers,
                           "scheme": "http", "client": ("127.0.0.1", 1), "server": ("test", 80),
                           "root_path": ""}, receive, send)
            return status[0]

        upload = asyncio.create_task(request("POST", "/api/findings/import", "editor", b"mine",
                                             [FINDINGS[:20], None, FINDINGS[20:]], b"filename=f.csv"))
        await asyncio.wait_for(started.wait(), 10)
        assert await request("GET", "/api/risks", "admin", b"approved", []) == 200
        go_on.set()
        assert await asyncio.wait_for(upload, 10) == 200

    asyncio.run(scenario())
    entries = [e for e in api.svc.list_audit() if e.entity_type in ("finding", "import_file")]
    assert len(entries) == 3 and {(e.user_id, e.reason, e.source) for e in entries} == {("editor", "mine", "api")}


def test_a_request_does_not_change_the_services_own_context():
    svc = RiskService(MemoryRepository(), actor="desk", source="gui")
    with request_context():
        assert (svc.actor, svc.source, svc.reason) == ("anonymous", "api", None)
        svc.actor, svc.reason = "someone", "why"
        with svc.context(actor="other"):
            assert (svc.actor, svc.reason) == ("other", "why")
        assert svc.actor == "someone"
        assert RiskService(MemoryRepository(), actor="new").actor == "someone"  # opened during the request
    assert (svc.actor, svc.source, svc.reason) == ("desk", "gui", None)


# -- the raw archive ----------------------------------------------------------------------------------

def replaced(file, content, **changes):
    return {**file, "content_b64": base64.b64encode(content).decode(),
            "sha256": hashlib.sha256(content).hexdigest(), "size": len(content), **changes}


@pytest.mark.parametrize("role,replace", [("editor", "false"), ("admin", "false"), ("admin", "true")])
def test_an_import_cannot_change_an_archived_file(api, role, replace):
    assert api.call("editor", "POST", "/api/findings/import?filename=f.csv", content=FINDINGS).status_code == 200
    data = api.svc.export_data()
    file = data["import_files"][0]
    fake = b"Title,Found,Severity\nHarmless,2026-01-10,Low\n"
    for changed in (replaced(file, fake), replaced(file, fake, sha256=file["sha256"]),
                    {**file, "filename": "other.csv"}, {**file, "received_at": "2020-01-01"},
                    {**file, "created_at": "2020-01-01T00:00:00+00:00"}):
        r = api.call(role, "POST", f"/api/import?replace={replace}", json={**data, "import_files": [changed]})
        assert r.status_code == 409, r.text
    assert api.svc.export_data()["import_files"] == [file]
    # the same data again is fine, and so is the archive in a new system
    assert api.call(role, "POST", f"/api/import?replace={replace}", json=data).status_code == 200
    new = RiskService(MemoryRepository())
    new.import_data(data)
    assert new.verify_audit()["ok"] and api.svc.verify_audit()["ok"]


def test_a_new_archived_file_must_match_its_checksum():
    svc = RiskService(MemoryRepository())
    svc.import_findings(FINDINGS, "f.csv")
    file = svc.export_data()["import_files"][0]
    for bad in ({"sha256": "0" * 64}, {"size": 1}, {"content_b64": "not base64!"}):
        with pytest.raises(ValidationError):
            RiskService(MemoryRepository()).import_data({"import_files": [{**file, **bad}]})


def test_verify_finds_a_file_that_was_replaced_before_this_was_refused(monkeypatch):
    svc = RiskService(MemoryRepository())
    svc.import_findings(FINDINGS, "f.csv")
    file = svc.export_data()["import_files"][0]
    monkeypatch.setattr(RiskService, "_check_archive_import", lambda self, files: None)  # an earlier version
    svc.import_data({"import_files": [replaced(file, b"Title,Found,Severity\n")]}, replace=False)
    result = svc.verify_audit()
    assert not result["ok"] and not result["chain_errors"]
    assert [e["error"] for e in result["data_errors"]] == ["f.csv: the file was replaced after it was archived"]
    with pytest.raises(ConflictError):
        monkeypatch.undo()
        svc.import_data({"import_files": [file]}, replace=False)
