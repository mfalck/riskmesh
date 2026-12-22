"""
Sandboxes: temporary analyses of a workspace in storage of their own (docs/SANDBOXES.md). They start
empty or as a copy, never change the main analysis, use its users, become read-only when they expire
or are archived, and keep a fingerprint when deleted.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from riskmesh import bootstrap
from riskmesh.bootstrap import Workspaces, archive_sandbox, create_sandbox, delete_sandbox, extend_sandbox
from riskmesh.config import Settings, load_settings
from riskmesh.domain import audit
from riskmesh.domain.errors import ConflictError, NotFoundError, PermissionDenied, ValidationError
from riskmesh.domain.models import AssuranceReport, AuditEntry, SandboxRecord
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.services import sandboxes as sandbox_rules
from riskmesh.services.datasets import seed
from riskmesh.storage import MemoryRepository

pytest.importorskip("sqlalchemy")
PW = "correct horse battery"


def settings(tmp_path, **extra) -> Settings:
    workspaces = {"default": {"title": "Default", "backend": "memory"},
                  "acme": {"title": "ACME", "backend": "memory"}}
    return Settings(backend="memory", workspaces=workspaces, sandbox_path=str(tmp_path / "sandboxes"),
                    **extra).validate()


@pytest.fixture
def ws(tmp_path):
    spaces = Workspaces(settings(tmp_path), actor="ada", source="test")
    seed(spaces.service(), "demo")
    yield spaces
    spaces.close()


def without_register(data):
    return {k: v for k, v in data.items() if k != "sandbox_records"}


# -- making one -----------------------------------------------------------------------------------------

def test_a_copy_never_changes_the_main_analysis(ws):
    main = ws.service()
    before = main.export_data()
    record = create_sandbox(main, ws.settings, "Q3 acquisition", "2030-01-31", "What if we buy", "copy")
    assert (record.slug, record.owner, record.status, record.file) == (
        "q3-acquisition", "ada", "active", "default/q3-acquisition.db")
    sandbox = ws.service("default~q3-acquisition")
    assert sorted(r.name for r in sandbox.list_risks()) == sorted(r.name for r in main.list_risks())
    sandbox.create_business_unit("Target company")
    sandbox.delete_risk(sandbox.list_risks()[0].id)
    assert without_register(main.export_data()) == without_register(before)
    assert not main.is_sandbox and sandbox.is_sandbox
    assert main.verify_audit()["ok"] and sandbox.verify_audit()["ok"]
    # the main audit trail records the sandbox; its own changes are only in its own log
    assert any(e.entity_type == "sandbox_record" for e in main.repo.list(AuditEntry))
    assert not any(e.details == "Target company" for e in main.repo.list(AuditEntry))


def test_a_copy_knows_its_originals(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "Copy", "2030-01-31", source="copy")
    info = ws.service("default~copy").sandbox_info()
    for risk in main.list_risks():
        assert info.origins[f"risk:{risk.id}"] == audit.state_hash(risk)


def test_an_empty_one_and_one_of_chosen_units(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "Blank", "2030-01-31")
    assert ws.service("default~blank").list_risks() == []
    units = {u.name: u for u in main.list_business_units()}
    create_sandbox(main, ws.settings, "IT only", "2030-01-31", source="units", unit_ids=[units["IT"].id])
    it = ws.service("default~it-only")
    below = {units["IT"].id, units["Software Development"].id}
    expected = {r.name for r in main.list_risks() if r.business_unit_id in below}
    assert {r.name for r in it.list_risks()} == expected
    copied = {r.id for r in it.list_risks()}
    assert all(c.risk_a_id in copied and c.risk_b_id in copied for c in it.list_correlations())
    assert all(set(c.risk_ids) <= copied for c in it.list_controls())
    assert it.verify_audit()["ok"]


def test_requests_are_checked_before_anything_is_made(ws, tmp_path):
    main = ws.service()
    for kwargs, error in ((dict(title=""), ValidationError), (dict(expires_on="2001-01-01"), ValidationError),
                          (dict(expires_on="soon"), ValidationError), (dict(source="all"), ValidationError),
                          (dict(source="units", unit_ids=[]), ValidationError),
                          (dict(source="units", unit_ids=["nope"]), NotFoundError)):
        args = {"title": "T", "expires_on": "2030-01-31", **kwargs}
        with pytest.raises(error):
            create_sandbox(main, ws.settings, **args)
    assert (main.list_sandboxes() == [] and not (tmp_path / "sandboxes" / "default").exists()) or \
        not any((tmp_path / "sandboxes" / "default").iterdir())


def test_names_are_addresses_never_paths(ws, tmp_path):
    main = ws.service()
    record = create_sandbox(main, ws.settings, "../../Ætt? x", "2030-01-31")
    assert record.slug == "tt-x" and record.file == "default/tt-x.db"
    assert (tmp_path / "sandboxes" / "default" / "tt-x.db").is_file()
    assert create_sandbox(main, ws.settings, "../../Ætt? x", "2030-01-31").slug == "tt-x-2"
    assert create_sandbox(main, ws.settings, "!!!", "2030-01-31").slug == "sandbox"
    # the register is data: the path in it is never used, and a slug of another form is never opened
    main._update_sandbox_record("tt-x", file="../../outside.db")
    assert bootstrap.open_sandbox(main, ws.settings, "tt-x").sandbox_info().slug == "tt-x"
    main._update(SandboxRecord, main.get_sandbox("tt-x").id, {"slug": "../x"})
    with pytest.raises(ConflictError, match="not a valid sandbox name"):
        bootstrap.open_sandbox(main, ws.settings, "../x")
    assert "default~../x" not in ws and "default~A B" not in ws


FORGED = {"id": "11111111-1111-1111-1111-111111111111", "slug": "stolen", "title": "x", "owner": "mallory",
          "expires_on": "2030-01-31", "status": "active", "source": "empty", "unit_ids": [],
          "file": "acme/secret-deal.db"}


def test_a_register_entry_from_a_file_never_reaches_another_workspace(ws, tmp_path):
    """Security review R3-H1: an import must not open, change or delete another workspace's sandbox."""
    acme = ws.service("acme")
    seed(acme, "demo")
    create_sandbox(acme, ws.settings.for_workspace("acme"), "Secret deal", "2030-01-31", source="copy")
    theirs = tmp_path / "sandboxes" / "acme" / "secret-deal.db"
    main = ws.service()
    # merging an entry into the register is refused (an editor's import)
    with pytest.raises(ConflictError, match="not imported"):
        main.import_data({"sandbox_records": [FORGED]}, replace=False)
    with pytest.raises(ConflictError, match="not imported"):
        main.import_data({"sandbox_records": [{**FORGED, "slug": "secret-deal"}]}, replace=False)
    assert main.list_sandboxes(include_deleted=True) == []
    # a restore keeps the register, but its paths are never used: there is no file of that name here
    main.import_data({**main.export_data(), "sandbox_records": [FORGED, {**FORGED, "id": "2" * 32,
                                                                          "slug": "secret-deal"}]})
    for slug in ("stolen", "secret-deal"):
        with pytest.raises(NotFoundError, match="missing"):
            ws.service(f"default~{slug}")
        record, error = delete_sandbox(main, ws.settings, slug)
        assert record.status == "deleted"
    assert theirs.is_file() and ws.service("acme~secret-deal").list_risks()
    # and a copy of their file in this workspace's folder is not opened either: its mark names acme
    main.import_data({**main.export_data(), "sandbox_records": [{**FORGED, "id": "3" * 32, "slug": "copied"}]})
    ws.forget("acme~secret-deal")
    (tmp_path / "sandboxes" / "default").mkdir(parents=True, exist_ok=True)
    (tmp_path / "sandboxes" / "default" / "copied.db").write_bytes(theirs.read_bytes())
    with pytest.raises(ConflictError, match="not marked as sandbox 'copied' of this workspace"):
        ws.service("default~copied")


def test_merging_a_workspace_s_own_export_keeps_its_register(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "Project", "2030-01-31")
    before = main.list_sandboxes()
    main.import_data(main.export_data(), replace=False)
    assert main.list_sandboxes() == before
    changed = main.export_data()
    changed["sandbox_records"][0]["owner"] = "mallory"
    with pytest.raises(ConflictError, match="not imported"):
        main.import_data(changed, replace=False)


def test_a_limit_per_workspace(tmp_path):
    spaces = Workspaces(settings(tmp_path, sandbox_max=2), actor="ada")
    main = spaces.service()
    create_sandbox(main, spaces.settings, "One", "2030-01-31")
    record = create_sandbox(main, spaces.settings, "Two", "2030-01-31")
    with pytest.raises(ConflictError, match=r"sandboxes\.max"):
        create_sandbox(main, spaces.settings, "Three", "2030-01-31")
    delete_sandbox(main, spaces.settings, record.slug, close=lambda: spaces.forget(f"default~{record.slug}"))
    create_sandbox(main, spaces.settings, "Three", "2030-01-31")
    spaces.close()


def test_turned_off(tmp_path):
    spaces = Workspaces(settings(tmp_path, sandboxes_enabled=False), actor="ada")
    with pytest.raises(ConflictError, match="turned off"):
        create_sandbox(spaces.service(), spaces.settings, "One", "2030-01-31")
    spaces.close()


# -- what a sandbox is not ------------------------------------------------------------------------------

def test_no_periods_users_or_sandboxes_in_a_sandbox(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31", source="copy")
    sandbox = ws.service("default~s")
    for attempt in (lambda: sandbox.close_period("2026-11"), lambda: sandbox.create_user("bo", "admin", PW),
                    lambda: sandbox.reset_all(), lambda: seed(sandbox, "demo")):
        with pytest.raises(ConflictError):
            attempt()
    with pytest.raises(ConflictError, match="cannot have sandboxes"):
        create_sandbox(sandbox, ws.settings, "Inner", "2030-01-31")
    assert sandbox.list_periods() == []


def test_the_mark_stays_and_never_spreads(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31", source="copy")
    sandbox = ws.service("default~s")
    exported = json.loads(json.dumps(sandbox.export_data()))
    with pytest.raises(ConflictError, match="export of the sandbox"):
        main.import_data(exported)  # the main analysis would become a sandbox
    sandbox.import_data({k: v for k, v in exported.items() if k != "sandbox_infos"})
    assert sandbox.is_sandbox  # a sandbox stays one
    elsewhere = RiskService(MemoryRepository())
    elsewhere.import_data(exported)  # empty storage: the mark comes along
    assert elsewhere.is_sandbox and "TEMPORARY" in elsewhere.sandbox_notice()


# -- expiry, archiving and deleting ---------------------------------------------------------------------

def test_expired_means_read_only_until_extended(ws, monkeypatch):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31", source="copy")
    sandbox = ws.service("default~s")
    monkeypatch.setattr(sandbox_rules, "_today", lambda: "2030-02-01")
    assert sandbox.sandbox_state() == "expired" and "EXPIRED" in sandbox.sandbox_notice()
    assert main.sandbox_view(main.get_sandbox("s"))["state"] == "expired"
    with pytest.raises(ConflictError, match="expired on 2030-01-31"):
        sandbox.create_business_unit("x")
    assert sandbox.simulation_report(n_trials=500, seed=1)["total"]  # reading and analyses still work
    extend_sandbox(main, ws.settings, "s", "2030-06-30")
    assert sandbox.sandbox_state() == "active"
    sandbox.create_business_unit("x")


def test_only_the_owner_or_an_admin_manages_it(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31")
    with main.context(actor="bo"):
        with pytest.raises(PermissionDenied):
            extend_sandbox(main, ws.settings, "s", "2030-06-30", role="editor")
        extend_sandbox(main, ws.settings, "s", "2030-06-30", role="admin")
    extend_sandbox(main, ws.settings, "s", "2030-07-31", role="editor")  # ada owns it


def test_archived_is_read_only_for_good(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31", source="copy")
    archive_sandbox(main, ws.settings, "s")
    sandbox = ws.service("default~s")
    assert "ARCHIVED" in sandbox.sandbox_notice() and sandbox.list_risks()
    with pytest.raises(ConflictError, match="archived"):
        sandbox.create_business_unit("x")
    for again in (lambda: extend_sandbox(main, ws.settings, "s", "2030-06-30"),
                  lambda: archive_sandbox(main, ws.settings, "s")):
        with pytest.raises(ConflictError):
            again()


def test_deleting_removes_the_data_and_keeps_a_fingerprint(ws, tmp_path):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31", source="copy")
    sandbox = ws.service("default~s")
    fingerprint = audit.sha256(sandbox.export_data())
    record, error = delete_sandbox(main, ws.settings, "s", close=lambda: ws.forget("default~s"))
    assert error is None and record.status == "deleted" and record.deleted_fingerprint == fingerprint
    assert record.deleted_by == "ada" and record.deleted_at
    assert not (tmp_path / "sandboxes" / "default" / "s.db").exists()
    assert "default~s" not in ws and main.list_sandboxes() == []
    assert [r.slug for r in main.list_sandboxes(include_deleted=True)] == ["s"]
    with pytest.raises(NotFoundError, match="deleted"):
        bootstrap.open_sandbox(main, ws.settings, "s")
    assert create_sandbox(main, ws.settings, "S", "2030-01-31").slug == "s-2"  # the name stays taken
    assert main.verify_audit()["ok"]


# -- the API: the workspace's users, roles and addresses -------------------------------------------------

@pytest.fixture
def api(tmp_path):
    app = create_app(settings=settings(tmp_path, auth_mode="local"))
    spaces = app.state.workspaces
    main = spaces.service("default")
    for name, role in (("ada", "admin"), ("eve", "editor"), ("bo", "editor"), ("val", "viewer")):
        main.create_user(name, role, PW)
    spaces.service("acme").create_user("anna", "admin", PW)
    with TestClient(app) as client:
        def login(name, workspace="default"):
            r = client.post("/api/auth/login", json={"username": name, "password": PW},
                            headers={"X-Workspace": workspace})
            return {"Authorization": f"Bearer {r.json()['token']}"}
        yield client, login, spaces


def test_the_api_reaches_a_sandbox_with_the_workspaces_logins(api):
    c, login, _ = api
    eve, val = login("eve"), login("val")
    r = c.post("/api/sandboxes", json={"title": "Project X", "expires_on": "2030-01-31"}, headers=eve)
    assert r.status_code == 201 and r.json()["workspace"] == "default~project-x" and r.json()["owner"] == "eve"
    there = {"X-Workspace": "default~project-x"}
    assert c.post("/api/business-units", json={"name": "Project"}, headers={**eve, **there}).status_code == 201
    assert [u["name"] for u in c.get("/api/business-units", headers={**val, **there}).json()] == ["Project"]
    assert c.get("/api/business-units", headers=val).json() == []  # not in the main analysis
    assert c.post("/api/business-units", json={"name": "No"}, headers={**val, **there}).status_code == 403
    info = c.get("/api/sandbox", headers={**val, **there}).json()
    assert info["sandbox"] and info["state"] == "active" and "TEMPORARY" in info["notice"]
    assert "origins" not in info["info"]
    assert c.get("/api/auth/me", headers={**val, **there}).json()["sandbox"] == "active"
    cfg = c.get("/api/auth/config", headers=there).json()
    assert cfg["workspace"] == {"id": "default~project-x", "title": "Project X", "demo": False, "sandbox": "active", "currency": "DKK"}
    assert c.get("/api/sandbox", headers=val).json() == {"sandbox": False, "state": None, "notice": None,
                                                          "info": None}
    # logging in at the sandbox's address is logging in to its workspace
    assert c.get("/api/risks", headers={**login("val", "default~project-x"), **there}).status_code == 200
    assert c.get("/api/users", headers={**login("ada"), **there}).status_code == 409


def test_the_api_keeps_workspaces_and_owners_apart(api):
    c, login, _ = api
    eve, bo, ada, anna = login("eve"), login("bo"), login("ada"), login("anna", "acme")
    c.post("/api/sandboxes", json={"title": "Project X", "expires_on": "2030-01-31"}, headers=eve)
    there = {"X-Workspace": "default~project-x"}
    assert c.get("/api/risks", headers={**anna, **there}).status_code == 401  # acme's login
    assert c.get("/api/risks", headers=there).status_code == 401
    assert c.get("/api/risks", headers={**anna, "X-Workspace": "acme~project-x"}).status_code == 404
    assert c.get("/api/risks", headers={**eve, "X-Workspace": "default~nope"}).status_code == 404
    assert c.get("/api/risks", headers={**eve, "X-Workspace": "default~../x"}).status_code == 404
    forged = {"sandbox_records": [{"id": "1" * 32, "slug": "x", "title": "x", "owner": "eve", "expires_on": "2030-01-31",
                                   "status": "active", "source": "empty", "unit_ids": [], "file": "acme/x.db"}]}
    assert c.post("/api/import?replace=false", json=forged, headers=eve).status_code == 409
    assert c.patch("/api/sandboxes/project-x", json={"expires_on": "2030-06-30"}, headers=bo).status_code == 403
    assert c.delete("/api/sandboxes/project-x", headers=bo).status_code == 403
    assert c.post("/api/sandboxes/project-x/archive", headers=ada).status_code == 200
    assert c.post("/api/business-units", json={"name": "No"}, headers={**eve, **there}).status_code == 409
    r = c.delete("/api/sandboxes/project-x", headers=eve)
    assert r.status_code == 200 and r.json()["state"] == "deleted" and r.json()["file_removed"]
    assert c.get("/api/risks", headers={**eve, **there}).status_code == 404
    listed = c.get("/api/sandboxes?include_deleted=true", headers=eve).json()
    assert [(x["slug"], x["state"]) for x in listed] == [("project-x", "deleted")] and "file" not in listed[0]


def test_a_copy_through_the_api(api):
    c, login, spaces = api
    seed(spaces.service("default"), "demo")
    eve = login("eve")
    r = c.post("/api/sandboxes", json={"title": "Copy", "expires_on": "2030-01-31", "source": "copy"}, headers=eve)
    assert r.status_code == 201
    risks = c.get("/api/risks", headers={**eve, "X-Workspace": "default~copy"}).json()
    assert len(risks) == len(spaces.service("default").list_risks())


# -- configuration and the CLI --------------------------------------------------------------------------

def test_configuration(tmp_path, monkeypatch):
    for name in ("RISKMESH_CONFIG", "RISKMESH_BACKEND", "RISKMESH_JSON_PATH", "RISKMESH_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    cfg = tmp_path / "riskmesh.toml"
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "data.json"\n\n'
                   '[sandboxes]\npath = "temp"\nmax = 5\n', encoding="utf-8")
    s = load_settings(str(cfg))
    assert Path(s.sandbox_path) == (tmp_path / "temp").resolve() and s.sandbox_max == 5
    monkeypatch.setenv("RISKMESH_WORKSPACE", "default~q3")
    s = load_settings(str(cfg))
    assert (s.workspace, s.sandbox, s.address, s.backend) == ("default", "q3", "default~q3", "json")
    assert s.for_workspace("default").sandbox is None
    monkeypatch.delenv("RISKMESH_WORKSPACE")
    cfg.write_text('[storage]\nbackend = "json"\njson_path = "temp/data.json"\n\n[sandboxes]\npath = "temp"\n',
                   encoding="utf-8")
    with pytest.raises(ValueError, match="holds the storage"):
        load_settings(str(cfg))


def test_the_cli(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation.cli import main as cli
    for name in ("RISKMESH_CONFIG", "RISKMESH_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "data.json"))
    assert cli(["demo"]) == 0
    assert cli(["sandbox", "create", "What if IT", "--unit", "IT", "--expires", "2030-01-31"]) == 0
    assert "riskmesh -w default~what-if-it" in capsys.readouterr().out
    assert cli(["-w", "default~what-if-it", "risks"]) == 0
    out = capsys.readouterr()
    assert "TEMPORARY" in out.err and "Ransomware attack" in out.out and "TEMPORARY" not in out.out
    assert cli(["sandbox", "list"]) == 0 and "default~what-if-it" in capsys.readouterr().out
    assert cli(["-w", "default~what-if-it", "sandbox", "list"]) == 1
    assert cli(["sandbox", "delete", "what-if-it"]) == 1  # needs --yes
    assert (tmp_path / "sandboxes" / "default" / "what-if-it.db").is_file()
    assert cli(["sandbox", "delete", "what-if-it", "--yes"]) == 0
    assert not (tmp_path / "sandboxes" / "default" / "what-if-it.db").exists()
    assert cli(["-w", "default~what-if-it", "risks"]) == 1


# -- marked in every report and file --------------------------------------------------------------------

def test_reports_and_workbooks_say_it_is_a_sandbox(ws):
    import io

    from openpyxl import load_workbook

    from riskmesh.services.reporting import facts_to_csv
    main = ws.service()
    create_sandbox(main, ws.settings, "Q3 acquisition", "2030-01-31", source="copy")
    sandbox = ws.service("default~q3-acquisition")
    notice = sandbox.sandbox_notice()
    customer = sandbox.list_customers()[0]
    report = sandbox.customer_report(customer.id)
    assert report["sandbox_notice"] == notice and report["demo_notice"]  # a copy of demo data is both
    assert '<p class="sandbox">' in sandbox.customer_report_html(customer.id)
    for content in (sandbox.export_excel(), sandbox.export_customer_workbook(customer.id),
                    sandbox.export_dora_extract(customer.id)):
        sheet = load_workbook(io.BytesIO(content))["Read me"]
        assert "DEMO DATA" in sheet["A1"].value and "TEMPORARY" in sheet["A2"].value
    assert sandbox.dora_extract(customer.id)["notices"][1] == notice
    header = facts_to_csv([], {}, [], sandbox.demo_notice(), notice).lstrip("﻿").splitlines()[0]
    assert header.startswith("demo_data,sandbox,")
    # the main analysis's reports are unchanged
    assert "sandbox_notice" not in main.customer_report(main.list_customers()[0].id)
    assert main.dora_extract(main.list_customers()[0].id)["notices"] == [main.demo_notice()]


def test_downloads_from_a_sandbox_say_so_in_their_names(api):
    c, login, _ = api
    eve = login("eve")
    c.post("/api/sandboxes", json={"title": "Project X", "expires_on": "2030-01-31"}, headers=eve)
    there = {**eve, "X-Workspace": "default~project-x"}
    for url in ("/api/export.xlsx", "/api/reports/facts.csv"):
        disposition = c.get(url, headers=there).headers["content-disposition"]
        assert 'filename="SANDBOX-project-x-riskmesh-' in disposition, url
        assert "SANDBOX" not in c.get(url, headers=eve).headers["content-disposition"]


# -- moving results back --------------------------------------------------------------------------------

FREQ, IMPACT = {"type": "poisson", "rate": 0.2}, {"dist": "fixed", "value": 100_000}


@pytest.fixture
def pair(ws):
    main = ws.service()
    create_sandbox(main, ws.settings, "S", "2030-01-31", source="copy")
    return main, ws.service("default~s")


def test_a_preview_changes_nothing_and_says_what_would_happen(pair):
    main, sandbox = pair
    first, second, third = sandbox.list_risks()[:3]
    sandbox.update_risk(first.id, description="better in the sandbox")
    main.update_risk(second.id, description="changed meanwhile")
    sandbox.update_risk(second.id, description="also changed here")
    before = main.export_data()
    preview = main.promotion_preview(sandbox, [first.id, second.id, third.id])
    status = {i["id"]: i for i in preview["items"]}
    assert status[first.id]["status"] == "update" and list(status[first.id]["changes"]) == ["description"]
    assert status[second.id]["status"] == "conflict" and "changed in the main analysis" in status[second.id]["reason"]
    assert status[third.id]["status"] == "unchanged"
    assert not preview["ok"] and main.export_data() == before
    with pytest.raises(ConflictError, match="conflicts or missing"):
        main.promote_from(sandbox, [first.id, second.id, third.id], preview["preview_hash"])


def test_moving_records_the_sandbox_as_the_source(pair):
    main, sandbox = pair
    risk = sandbox.list_risks()[0]
    sandbox.update_risk(risk.id, description="better in the sandbox")
    preview = main.promotion_preview(sandbox, [risk.id])
    result = main.promote_from(sandbox, [risk.id], preview["preview_hash"])
    assert result["moved"] == 1 and main.get_risk(risk.id).description == "better in the sandbox"
    entries = [e for e in main.repo.list(AuditEntry) if e.source == "sandbox:default~s"]
    assert any(e.entity_id == risk.id and e.action == "UPDATE" for e in entries)
    assert all(result["fingerprint"][:16] in (e.reason or "") for e in entries)
    info = sandbox.sandbox_info()
    assert len(info.promotions) == 1 and info.promotions[0]["by"] == "ada"
    # moved once: the same item is unchanged now, and a later change in the sandbox is an update again
    assert main.promotion_preview(sandbox, [risk.id])["items"][0]["status"] == "unchanged"
    sandbox.update_risk(risk.id, description="even better")
    assert main.promotion_preview(sandbox, [risk.id])["items"][0]["status"] == "update"
    assert main.verify_audit()["ok"] and sandbox.verify_audit()["ok"]


def test_ids_inside_lists_are_mapped_or_listed_as_missing(pair):
    main, sandbox = pair
    unit, (a, b) = sandbox.list_business_units()[0], sandbox.list_suppliers()[:2]
    own = sandbox.create_supplier("Only here")
    service = sandbox.create_service(unit.id, "Two clouds", supplier_ids=[a.id, own.id],
                                     redundancy_groups=[[a.id, own.id]])
    control = sandbox.create_control(unit.id, "Leavers lose access")
    report = sandbox._create(AssuranceReport, name="SOC 2 2025", supplier_id=a.id,
                             cuecs=[{"text": "Remove leavers", "control_ids": [control.id]}])
    ids = [service.id, report.id]
    assert {m["id"] for m in main.promotion_preview(sandbox, ids)["missing"]} == {own.id, control.id}
    mapping = {own.id: b.id, control.id: main.list_controls()[0].id}
    preview = main.promotion_preview(sandbox, ids, mapping)
    assert preview["ok"]
    main.promote_from(sandbox, ids, preview["preview_hash"], mapping)
    assert main.get_service(service.id).redundancy_groups == [[a.id, b.id]]
    assert main.get_assurance_report(report.id).cuecs[0]["control_ids"] == [mapping[control.id]]


def test_what_is_new_must_bring_what_it_refers_to_or_be_mapped(pair):
    main, sandbox = pair
    unit = sandbox.create_business_unit("Target company")
    risk = sandbox.create_risk(unit.id, "Integration fails", FREQ, IMPACT)
    preview = main.promotion_preview(sandbox, [risk.id])
    assert preview["items"][0]["status"] == "new" and not preview["ok"]
    assert preview["missing"] == [{"kind": "business_unit", "id": unit.id, "name": "Target company",
                                   "needed_by": ["Integration fails"]}]
    # move the unit too ...
    both = main.promotion_preview(sandbox, [risk.id, unit.id])
    assert both["ok"]
    main.promote_from(sandbox, [risk.id, unit.id], both["preview_hash"])
    assert main.get_risk(risk.id).business_unit_id == unit.id
    # ... or map it to one in the main analysis
    other = sandbox.create_risk(sandbox.create_business_unit("Another").id, "Other", FREQ, IMPACT)
    it = next(u for u in main.list_business_units() if u.name == "IT")
    mapped = main.promotion_preview(sandbox, [other.id], {other.business_unit_id: it.id})
    assert mapped["ok"]
    main.promote_from(sandbox, [other.id], mapped["preview_hash"], {other.business_unit_id: it.id})
    assert main.get_risk(other.id).business_unit_id == it.id


def test_a_conflict_can_be_moved_as_new(pair):
    main, sandbox = pair
    risk = sandbox.list_risks()[0]
    main.delete_risk(risk.id)
    preview = main.promotion_preview(sandbox, [risk.id])
    assert preview["items"][0]["status"] == "conflict" and "deleted" in preview["items"][0]["reason"]
    again = main.promotion_preview(sandbox, [], as_new=[risk.id])
    assert again["ok"] and again["items"][0]["status"] == "new"
    main.promote_from(sandbox, [], again["preview_hash"], as_new=[risk.id])
    moved = [r for r in main.list_risks() if r.name == risk.name]
    assert len(moved) == 1 and moved[0].id == again["items"][0]["new_id"] != risk.id


def test_a_change_after_the_preview_is_refused(pair):
    main, sandbox = pair
    risk = sandbox.list_risks()[0]
    sandbox.update_risk(risk.id, description="v1")
    preview = main.promotion_preview(sandbox, [risk.id])
    sandbox.update_risk(risk.id, description="v2")
    with pytest.raises(ConflictError, match="changed since the preview"):
        main.promote_from(sandbox, [risk.id], preview["preview_hash"])
    assert main.get_risk(risk.id).description != "v2"


def test_promoting_through_the_api_and_cli(api, tmp_path, monkeypatch, capsys):
    c, login, spaces = api
    seed(spaces.service("default"), "demo")
    eve, val = login("eve"), login("val")
    c.post("/api/sandboxes", json={"title": "S", "expires_on": "2030-01-31", "source": "copy"}, headers=eve)
    sandbox = spaces.service("default~s")
    risk = sandbox.list_risks()[0]
    sandbox.update_risk(risk.id, description="from the sandbox")
    body = {"ids": [risk.id]}
    assert c.post("/api/sandboxes/s/promote/preview", json=body, headers=val).status_code == 403
    preview = c.post("/api/sandboxes/s/promote/preview", json=body, headers=eve).json()
    assert preview["ok"] and preview["items"][0]["status"] == "update"
    r = c.post("/api/sandboxes/s/promote", json={**body, "preview_hash": preview["preview_hash"]}, headers=eve)
    assert r.status_code == 200 and r.json()["moved"] == 1
    assert c.get(f"/api/risks/{risk.id}", headers=eve).json()["description"] == "from the sandbox"
    assert c.post("/api/sandboxes/nope/promote/preview", json=body, headers=eve).status_code == 404


def test_promoting_from_the_cli(tmp_path, monkeypatch, capsys):
    from riskmesh.presentation.cli import main as cli
    for name in ("RISKMESH_CONFIG", "RISKMESH_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_BACKEND", "json")
    monkeypatch.setenv("RISKMESH_JSON_PATH", str(tmp_path / "data.json"))
    assert cli(["demo"]) == 0
    assert cli(["sandbox", "create", "S", "--copy", "--expires", "2030-01-31"]) == 0
    capsys.readouterr()
    assert cli(["sandbox", "promote", "s", "Ransomware attack"]) == 0
    assert "unchanged" in capsys.readouterr().out
    assert cli(["sandbox", "promote", "s", "No such thing"]) == 1
