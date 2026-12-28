"""A customer fetches the report released to it with its own token, and nothing else. Invented data only."""

import copy
import re

import pytest
from fastapi.testclient import TestClient
from test_api_roles import _all

from riskmesh.bootstrap import make_service
from riskmesh.config import Settings, load_settings
from riskmesh.domain.errors import AuthenticationError, ConflictError, NotFoundError, PermissionDenied, ValidationError
from riskmesh.domain.models import ENTITY_TYPES, AuditEntry, CustomerRelease, CustomerToken
from riskmesh.presentation import cli
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services.demo import seed_demo
from riskmesh.storage import MemoryRepository

PW = "correct horse battery"
OWN = ("/api/customer-report", "/api/customer-report.html", "/api/customer-report.docx")


@pytest.fixture(scope="module")
def filled():
    svc = RiskService(MemoryRepository())
    seed_demo(svc)
    svc.create_user("admin", "admin", PW)
    svc.create_user("ed", "editor", PW)
    # one calculation for the whole file: the figures are not what is tested here
    reports = {c.id: svc.customer_report(c.id) for c in svc.list_customers()}
    return svc, reports


@pytest.fixture
def svc(filled, monkeypatch):
    made, reports = filled
    s = RiskService(MemoryRepository())
    for cls in ENTITY_TYPES:
        for e in made.repo.list(cls):
            s.repo.save(copy.deepcopy(e))
    monkeypatch.setattr(RiskService, "customer_report", lambda self, cid, leave_out=(): copy.deepcopy(reports[cid]))
    return s


@pytest.fixture
def customers(svc):
    return svc.list_customers()[:2]


def released(svc, customer):
    return svc.release_customer_report(svc.prepare_customer_release(customer.id).id)


def client(svc, **settings):
    return TestClient(create_app(svc, Settings(**{"backend": "memory", "auth_mode": "local", **settings})))


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def log(svc, action):
    return [e for e in svc.repo.list(AuditEntry) if e.action == action]


# -- what the token opens ----------------------------------------------------------------------------------------

def test_the_token_opens_three_addresses_and_no_other_route(svc, customers):
    released(svc, customers[0])
    token = svc.issue_customer_token(customers[0].id)[0]
    c = client(svc)
    tried = 0
    body = {"current_password": PW, "new_password": PW + " 2"}                       # what /api/auth/password asks for
    for route in _all(c.app.routes):
        path = getattr(route, "path", "")
        if not path.startswith("/api") or path.startswith("/api/auth/oidc"):
            continue
        for method in set(getattr(route, "methods", None) or ()) - {"HEAD", "OPTIONS"}:
            url = re.sub(r"{[^}]*}", customers[0].id, path)
            for headers in (bearer(token), {"X-API-Key": token}):
                r = c.request(method, url, headers=headers, json=body if method != "GET" else None)
                if path in OWN:
                    assert r.status_code == 200, path
                elif path in ("/api/auth/config", "/api/auth/logout", "/api/auth/login"):    # open to everyone
                    assert customers[0].name not in r.text
                else:
                    assert r.status_code == 401, f"{method} {path}: {r.status_code}"
                tried += 1
    assert tried > 400
    assert c.get(OWN[0], headers=bearer(token)).status_code == 200                   # logging out did not touch it


def test_a_login_or_an_api_token_does_not_open_the_customers_addresses(svc, customers):
    released(svc, customers[0])
    admin = next(u for u in svc.list_users() if u.username == "admin")
    c = client(svc)
    for headers in ({}, bearer("rmc_x"), bearer(svc.issue_token(admin.id, "api")[0]), bearer(svc.issue_token(admin.id)[0])):
        for path in OWN:
            assert c.get(path, headers=headers).status_code == 401


def test_each_customer_gets_its_own(svc, customers):
    a, b = customers
    released(svc, a)
    ta, tb = (svc.issue_customer_token(x.id)[0] for x in (a, b))
    c = client(svc)
    got = c.get(OWN[0], headers=bearer(ta)).json()
    assert got["report"]["customer"]["name"] == a.name and got["number"] == 1
    r = c.get(OWN[0] + f"?customer_id={a.id}", headers=bearer(tb))
    assert r.status_code == 404 and "No report has been released" in r.text
    released(svc, b)
    assert c.get(OWN[0], headers=bearer(tb)).json()["report"]["customer"]["name"] == b.name
    page = c.get(OWN[1] + "?language=da", headers=bearer(ta))
    assert "Kunderapport" in page.text and a.name in page.text and b.name not in page.text
    word = c.get(OWN[2], headers=bearer(ta))
    assert word.content[:2] == b"PK" and "report-1.docx" in word.headers["content-disposition"]
    assert c.get(OWN[1] + "?language=xx", headers=bearer(ta)).status_code == 422


def test_without_a_login_customers_fetch_nothing(svc, customers):
    released(svc, customers[0])
    token = svc.issue_customer_token(customers[0].id)[0]
    assert client(svc, auth_mode="none").get(OWN[0], headers=bearer(token)).status_code == 404


def test_the_token_does_not_open_a_sandbox(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                                                      # its file is made there
    settings = Settings(backend="sql", sql_url=f"sqlite:///{(tmp_path / 'r.db').as_posix()}", auth_mode="local")
    main = make_service(settings)
    customer = main.create_customer("Example Bank")
    main.create_user("admin", "admin", PW)
    main.release_customer_report(main.prepare_customer_release(customer.id).id)
    token = main.issue_customer_token(customer.id)[0]
    c = TestClient(create_app(main, settings))
    admin = bearer(c.post("/api/auth/login", json={"username": "admin", "password": PW}).json()["token"])
    r = c.post("/api/sandboxes", json={"title": "Try", "expires_on": "2999-01-31"}, headers=admin)
    assert r.status_code == 201, r.text
    there = {"X-Workspace": "default~try"}
    assert c.get("/api/customers", headers={**admin, **there}).status_code == 200    # the sandbox is there
    assert c.post(f"/api/customers/{customer.id}/tokens", json={}, headers={**admin, **there}).status_code == 409
    assert c.get(OWN[0], headers=bearer(token)).status_code == 200
    assert c.get(OWN[0], headers={**bearer(token), **there}).status_code == 401


# -- releasing ---------------------------------------------------------------------------------------------------

def test_the_customer_sees_only_what_was_released(svc, customers, filled):
    a = customers[0]
    token = svc.issue_customer_token(a.id)[0]
    c = client(svc)
    draft = svc.prepare_customer_release(a.id)
    assert c.get(OWN[0], headers=bearer(token)).status_code == 404                   # a draft is not seen
    svc.release_customer_report(draft.id)
    svc.update_customer(a.id, name="Renamed since")                                  # nor a change since then
    assert c.get(OWN[0], headers=bearer(token)).json()["report"]["customer"]["name"] == a.name
    second = svc.prepare_customer_release(a.id)
    assert second.number == 2 and c.get(OWN[0], headers=bearer(token)).json()["number"] == 1
    third = svc.prepare_customer_release(a.id)                                       # replaces the draft
    assert third.number == 2 and [r.status for r in svc.customer_releases(a.id)] == ["draft", "released"]
    svc.release_customer_report(third.id)
    assert c.get(OWN[0], headers=bearer(token)).json()["number"] == 2
    with pytest.raises(ConflictError, match="Only a draft"):
        svc.release_customer_report(third.id)


def test_a_withdrawn_report_is_not_replaced_by_an_older_one(svc, customers):
    a = customers[0]
    first, second = released(svc, a), released(svc, a)
    with pytest.raises(ValidationError, match="Say why"):
        svc.withdraw_customer_release(second.id, " ")
    svc.withdraw_customer_release(second.id, "A wrong figure")
    assert svc.current_customer_release(a.id) is None
    with pytest.raises(ConflictError):
        svc.withdraw_customer_release(second.id, "again")
    assert svc.customer_releases(a.id)[1].id == first.id
    assert released(svc, a).number == 3 and svc.current_customer_release(a.id).number == 3


def test_segregation_of_duties_covers_a_release(svc, customers):
    svc.segregation_of_duties = True
    with svc.context(actor="ida"):
        draft = svc.prepare_customer_release(customers[0].id)
        with pytest.raises(PermissionDenied, match="Segregation"):
            svc.release_customer_report(draft.id)
    with svc.context(actor="bo"):
        assert svc.release_customer_report(draft.id).released_by == "bo"


def test_an_editor_prepares_and_an_administrator_releases(svc, customers):
    c, a = client(svc), customers[0]
    login = {u: bearer(c.post("/api/auth/login", json={"username": u, "password": PW}).json()["token"])
             for u in ("admin", "ed")}
    r = c.post(f"/api/customers/{a.id}/releases", headers=login["ed"])
    assert r.status_code == 201 and "report_data" not in r.json()
    rid = r.json()["id"]
    assert a.name in c.get(f"/api/customer-releases/{rid}/report.html", headers=login["ed"]).text
    for path, body in ((f"/api/customer-releases/{rid}/release", None), (f"/api/customers/{a.id}/tokens", {})):
        assert c.post(path, json=body, headers=login["ed"]).status_code == 403
        assert c.post(path, json=body, headers=login["admin"]).status_code in (200, 201)
    listed = c.get(f"/api/customers/{a.id}/tokens", headers=login["admin"]).json()
    assert len(listed) == 1 and "token_hash" not in listed[0]
    assert c.get(f"/api/customers/{a.id}/tokens", headers=login["ed"]).status_code == 403
    svc.role = "editor"                                                              # the desktop program, signed in
    with pytest.raises(PermissionDenied):
        svc.issue_customer_token(a.id)
    with pytest.raises(PermissionDenied):
        svc.withdraw_customer_release(rid, "x")


# -- the token ---------------------------------------------------------------------------------------------------

def test_a_token_ends(svc, customers):
    a = customers[0]
    released(svc, a)
    for days in (0, 367, None):
        with pytest.raises(ValidationError, match="1 to 366"):
            svc.issue_customer_token(a.id, days=days)
    token, record = svc.issue_customer_token(a.id)
    svc.resolve_customer_token(token)
    assert token not in str(record.to_dict()) and token not in str([e.to_dict() for e in svc.repo.list(AuditEntry)])
    svc.revoke_customer_token(record.id)
    old, expired = svc.issue_customer_token(a.id)
    expired.expires_at = "2020-01-01T00:00:00+00:00"
    svc.repo.save(expired)
    gone = svc.issue_customer_token(customers[1].id)[0]
    svc.delete_customer(customers[1].id)
    assert all(t.revoked for t in svc.customer_tokens(customers[1].id))
    for t in (token, old, gone, "", None, "rmc_guess"):
        with pytest.raises(AuthenticationError):
            svc.resolve_customer_token(t)


def test_a_customers_token_signs_nobody_in(svc, customers):
    token = svc.issue_customer_token(customers[0].id)[0]
    assert svc.resolve_token(token) is None


# -- the audit log, verification and backup ----------------------------------------------------------------------

def test_the_first_fetch_of_each_release_is_in_the_audit_log(svc, customers):
    a = customers[0]
    released(svc, a)
    token, record = svc.issue_customer_token(a.id, "Security team")
    c = client(svc)
    for _ in range(3):
        assert c.get(OWN[1], headers=bearer(token)).status_code == 200
    (entry,) = log(svc, "FETCH")
    assert "Security team" in entry.details and "Security team" in entry.user_id and entry.source == "api:customer"
    assert svc.customer_tokens(a.id)[0].last_used_at
    released(svc, a)
    c.get(OWN[0], headers=bearer(token))
    assert len(log(svc, "FETCH")) == 2 and svc.verify_audit()["ok"]


def test_a_report_changed_outside_is_not_shown_and_is_found(svc, customers):
    r = released(svc, customers[0])
    token = svc.issue_customer_token(customers[0].id)[0]
    r.report_data["customer"]["name"] = "Someone else"
    svc.repo.save(r)
    assert client(svc).get(OWN[0], headers=bearer(token)).status_code == 409
    assert any(e["entity_type"] == CustomerRelease.kind for e in svc.verify_audit()["data_errors"])


def test_a_token_put_in_or_moved_outside_riskmesh_is_found(svc, customers):
    _, record = svc.issue_customer_token(customers[0].id)
    assert svc.verify_audit()["ok"]
    record.customer_id = customers[1].id
    svc.repo.save(record)
    svc.repo.save(CustomerToken(customer_id=customers[0].id, token_hash="0" * 64, expires_at="2999-01-01"))
    errors = [e["error"] for e in svc.verify_audit()["data_errors"]]
    assert len(errors) == 2 and any("not issued" in e for e in errors) and any("changed outside" in e for e in errors)


def test_a_backup_has_the_releases_but_no_tokens(svc, customers):
    released(svc, customers[0])
    token = svc.issue_customer_token(customers[0].id)[0]
    backup = svc.backup_data()
    assert CustomerToken.kind not in backup["content"] and len(backup["content"][CustomerRelease.kind]) == 1
    new = RiskService(MemoryRepository())
    assert new.restore_data(backup)["verification"]["ok"]
    assert new.current_customer_release(customers[0].id) is None       # it may be old: someone releases it again
    assert [r.status for r in new.customer_releases(customers[0].id)] == ["withdrawn"]
    with pytest.raises(AuthenticationError):
        new.resolve_customer_token(token)


def test_the_audit_log_has_the_reports_fingerprint_and_not_a_copy(svc, customers):
    svc.prepare_customer_release(customers[0].id)
    entry = max(log(svc, "CREATE"), key=lambda e: e.seq)
    assert entry.changes["report_data"][1].startswith("sha256 ")


def test_nothing_is_fetched_when_nothing_is_released(svc, customers):
    record = svc.issue_customer_token(customers[0].id)[1]
    with pytest.raises(NotFoundError):
        svc.fetch_customer_release(record)


# -- the command line --------------------------------------------------------------------------------------------

def test_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "riskmesh.toml"
    config.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n', encoding="utf-8")

    def run(*args):
        code = cli.main(["--config", str(config), "third-party", *args])
        out = capsys.readouterr()
        return code, out.out + out.err
    make_service(load_settings(str(config))).create_customer("Example Bank")
    assert run("release", "publish", "Example Bank")[0] == 1
    assert run("release", "prepare", "Example Bank")[0] == 0
    assert run("release", "read", "Example Bank", "--file", "r.docx")[0] == 0 and (tmp_path / "r.docx").stat().st_size
    assert "report 1" in run("release", "publish", "Example Bank")[1]
    code, out = run("token", "create", "Example Bank", "--name", "Security")
    assert code == 0 and "rmc_" in out and "Security" in run("token", "list", "Example Bank")[1]
    assert run("token", "revoke", "Example Bank")[0] == 0 and "revoked" in run("token", "list", "Example Bank")[1]
    assert run("release", "withdraw", "Example Bank", "--reason", "Wrong")[0] == 0
    assert "withdrawn: Wrong" in run("release", "list", "Example Bank")[1]
    assert run("release", "list", "Nobody")[0] == 1
