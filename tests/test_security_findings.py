"""The weaknesses found by the CoreMesh assessment (F1-F6), each with the check that it stays fixed."""

import logging
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings, load_settings
from riskmesh.domain import audit
from riskmesh.presentation.api import create_app
from riskmesh.presentation.cli import main
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

PW = "correct horse battery"


# -- F1: a misspelt setting is refused, not ignored --------------------------------------------------------

@pytest.mark.parametrize("text, where", [
    ('[auth]\nmod = "local"\n', "[auth] mod"),            # would have left login off
    ('[auth.oidc]\nissuer_url = "x"\n', "[auth.oidc] issuer_url"),
    ('[storge]\nbackend = "json"\n', "[storge]"),
    ('[auth]\noidc = "x"\n', "[auth] oidc"),
])
def test_a_setting_riskmesh_does_not_know_is_refused(tmp_path, text, where):
    path = tmp_path / "riskmesh.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=r"is not a setting RiskMesh knows|must be a table") as e:
        load_settings(str(path))
    assert where in str(e.value)


def test_the_template_and_free_tables_are_accepted(tmp_path):
    from riskmesh.config import write_template
    write_template(tmp_path / "riskmesh.toml")
    assert load_settings(str(tmp_path / "riskmesh.toml"))
    path = tmp_path / "other.toml"
    path.write_text('[auth.oidc.role_map]\n"RiskMesh Admins" = "admin"\n', encoding="utf-8")
    assert load_settings(str(path)).oidc_role_map == {"RiskMesh Admins": "admin"}


def test_a_mistake_says_what_was_probably_meant(tmp_path):
    path = tmp_path / "riskmesh.toml"
    path.write_text('[auth]\nsesion_hours = 4\n', encoding="utf-8")
    with pytest.raises(ValueError, match="Did you mean 'session_hours'"):
        load_settings(str(path))


# -- F2: the database password is never shown ----------------------------------------------------------------

def test_the_database_password_is_not_shown(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RISKMESH_SQL_URL", "postgresql+psycopg://risk:Hemmeligt-42@db.example:5432/risk")
    monkeypatch.setenv("RISKMESH_BACKEND", "sql")
    settings = load_settings()
    assert "Hemmeligt-42" not in str(settings.public())
    assert settings.public()["sql_url"] == "postgresql+psycopg://risk:***@db.example:5432/risk"
    assert main(["workspaces"]) == 0
    assert main(["config", "show"]) == 0
    shown = capsys.readouterr()
    assert "Hemmeligt-42" not in shown.out + shown.err
    assert "risk:***@db.example" in shown.out


# -- F3: sign-ins and refusals are logged -----------------------------------------------------------------

def _app(**extra):
    svc = RiskService(MemoryRepository())
    svc.create_user("admin", "admin", PW)
    svc.create_user("vi", "viewer", PW)
    return svc, TestClient(create_app(svc, Settings(backend="memory", auth_mode="local", **extra)))


def test_sign_ins_and_refusals_are_logged_without_secrets(caplog):
    _, client = _app()
    with caplog.at_level(logging.INFO, logger="riskmesh.security"):
        assert client.post("/api/auth/login", json={"username": "vi", "password": "wrong password"}).status_code == 401
        token = client.post("/api/auth/login", json={"username": "vi", "password": PW}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        assert client.post("/api/users", json={"username": "x1", "role": "viewer", "password": PW},
                           headers=auth).status_code == 403
        assert client.get("/api/risks").status_code == 401
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "riskmesh.security")
    assert "Sign-in failed: user='vi'" in text
    assert "Signed in with a password: user=vi" in text
    assert "Refused, not allowed: user=vi" in text and "POST /api/users" in text
    assert "Refused, not signed in" in text and "GET /api/risks" in text
    assert "address=" in text
    assert PW not in text and "wrong password" not in text and token not in text


# -- F4: a user closed at the identity provider is not let in for long ---------------------------------------

def test_an_sso_users_api_tokens_last_at_most_30_days():
    svc = RiskService(MemoryRepository())
    local = svc.create_user("ann", "editor", PW)
    sso = svc.upsert_external_user("https://idp.example|42", "bob", "editor")
    _, never = svc.issue_token(sso.id, "api", hours=None)
    _, year = svc.issue_token(sso.id, "api", hours=24 * 365)
    _, week = svc.issue_token(sso.id, "api", hours=24 * 7)
    _, kept = svc.issue_token(local.id, "api", hours=None)
    limit = datetime.now(timezone.utc) + timedelta(days=30, minutes=1)
    for record in (never, year):
        assert record.expires_at and datetime.fromisoformat(record.expires_at) <= limit
    assert datetime.fromisoformat(week.expires_at) < datetime.now(timezone.utc) + timedelta(days=8)
    assert kept.expires_at is None    # a local user is closed in RiskMesh itself


def test_an_sso_session_has_its_own_shorter_length(tmp_path):
    assert Settings().oidc_session_hours == 8
    path = tmp_path / "riskmesh.toml"
    path.write_text("[auth.oidc]\nsession_hours = 0.1\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"auth\.oidc\.session_hours"):
        load_settings(str(path))


# -- F6: the audit log says who by id, under a new hash version ---------------------------------------------

def test_the_audit_log_records_the_users_id():
    svc, client = _app()
    admin = svc.list_users()[0] if svc.list_users()[0].username == "admin" else svc.list_users()[1]
    token = client.post("/api/auth/login", json={"username": "admin", "password": PW}).json()["token"]
    r = client.post("/api/persons", json={"name": "Ann Example"},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.status_code in (200, 201), r.text
    entry = [e for e in svc.list_audit() if e.entity_type == "person"][-1]
    assert (entry.user_id, entry.actor_id, entry.hash_version) == ("admin", admin.id, audit.HASH_VERSION)
    assert svc.verify_audit()["ok"]


def test_the_id_is_covered_by_the_hash_and_old_entries_still_verify():
    svc = RiskService(MemoryRepository())
    with svc.context(actor="ann", actor_id="user-1"):
        svc.create_person("Ann Example")
    entry = svc.list_audit()[-1]
    assert entry.actor_id == "user-1"
    forged = type(entry).from_dict({**entry.to_dict(), "actor_id": "user-2"})
    assert audit.entry_hash(forged) != entry.hash
    old = type(entry).from_dict({**entry.to_dict(), "actor_id": None, "hash_version": None})
    assert audit.entry_hash(old) == audit.record_hash(old.to_dict(), audit.HASHED_FIELDS_V1)
    with pytest.raises(ValueError, match="hash version 9"):
        audit.entry_hash(type(entry).from_dict({**entry.to_dict(), "hash_version": 9}))


def test_a_changed_actor_does_not_keep_the_earlier_id():
    svc = RiskService(MemoryRepository())
    svc.actor, svc.actor_id = "ann", "user-1"
    svc.actor = "bob"
    assert svc.actor_id is None
