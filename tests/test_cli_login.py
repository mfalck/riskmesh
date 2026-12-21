"""With login turned on, the command line signs in: a token or a password, the user's role, and their name alone."""

import pytest

from riskmesh.bootstrap import make_service
from riskmesh.config import load_settings
from riskmesh.domain.errors import PermissionDenied
from riskmesh.domain.models import AuditEntry
from riskmesh.presentation import cli
from riskmesh.services.core import person_behind

PW = "correct horse battery"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for name in ("RISKMESH_CONFIG", "RISKMESH_BACKEND", "RISKMESH_JSON_PATH", "RISKMESH_SQL_URL",
                 "RISKMESH_WORKSPACE", "RISKMESH_API_KEY", "RISKMESH_AUTH_MODE", "RISKMESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


class Desk:
    """A workspace with login, and somebody at the command line of it."""

    def __init__(self, tmp_path, monkeypatch, mode="local"):
        self.monkeypatch = monkeypatch
        self.config = tmp_path / "riskmesh.toml"
        self.config.write_text(f'[storage]\nbackend = "sql"\nsql_url = "sqlite:///data.db"\n[auth]\nmode = "{mode}"\n'
                               '[audit]\nsegregation_of_duties = true\n', encoding="utf-8")
        self.asked = []
        self.terminal(True)

    def terminal(self, there):
        self.monkeypatch.setattr(cli, "_terminal", lambda: there)

    def passwords(self, *answers):
        left = list(answers)

        def ask(prompt):
            self.asked.append(prompt)
            return left.pop(0)
        self.monkeypatch.setattr(cli.getpass, "getpass", ask)

    def run(self, *args, password=None):
        if password is not None:
            self.passwords(password)
        return cli.main(["--config", str(self.config), *args])

    def service(self):
        return make_service(load_settings(str(self.config)), actor="setup")


@pytest.fixture
def desk(tmp_path, monkeypatch):
    d = Desk(tmp_path, monkeypatch)
    svc = d.service()
    with svc.repo:
        for name, role in (("boss", "admin"), ("anna", "editor"), ("vera", "viewer")):
            svc.create_user(name, role, PW)
        unit = svc.create_business_unit("IT")
        svc.create_risk(unit.id, "Fire", frequency={"type": "poisson", "rate": 0.1},
                            impact={"dist": "uniform", "min": 900.0, "max": 1100.0})
    return d


def token(desk, name):
    svc = desk.service()
    with svc.repo:
        user = next(u for u in svc.list_users() if u.username == name)
        return svc.issue_token(user.id, "api", "script")[0]


def last_entry(desk):
    svc = desk.service()
    with svc.repo:
        return max(svc.repo.list(AuditEntry), key=lambda e: e.seq)


def test_nothing_is_shown_without_signing_in(desk, capsys):
    desk.terminal(False)
    assert desk.run("--user", "boss", "risks") == 1
    out = capsys.readouterr()
    assert "Fire" not in out.out and "RISKMESH_TOKEN" in out.err


def test_a_wrong_password_is_refused(desk, capsys):
    assert desk.run("--user", "boss", "risks", password="something else") == 1
    out = capsys.readouterr()
    assert "Fire" not in out.out and "Wrong username or password" in out.err


def test_the_password_signs_in_and_the_log_has_the_user_alone(desk, capsys):
    assert desk.run("--user", "boss", "users", "role", "vera", "editor", password=PW) == 0
    entry = last_entry(desk)
    assert (entry.user_id, entry.source) == ("boss", "cli")


def test_a_token_signs_in_without_a_question(desk, capsys):
    desk.monkeypatch.setenv("RISKMESH_TOKEN", token(desk, "vera"))
    desk.terminal(False)
    assert desk.run("risks") == 0
    assert "Fire" in capsys.readouterr().out
    assert desk.run("--user", "boss", "risks") == 1     # a token cannot be used as somebody else
    assert "belongs to 'vera'" in capsys.readouterr().err
    desk.monkeypatch.setenv("RISKMESH_TOKEN", "rm_nothing")
    assert desk.run("risks") == 1


def test_the_role_decides(desk, tmp_path, capsys):
    out = tmp_path / "all.json"
    assert desk.run("--user", "vera", "export", str(out), password=PW) == 0       # a viewer sees everything
    assert desk.run("--user", "vera", "import", str(out), "--merge", password=PW) == 1
    assert "needs the role 'editor'" in capsys.readouterr().err
    assert desk.run("--user", "anna", "import", str(out), "--merge", password=PW) == 0
    assert desk.run("--user", "anna", "import", str(out), password=PW) == 1       # replacing everything
    assert "needs the role 'admin'" in capsys.readouterr().err
    for command in (("users", "list"), ("users", "role", "anna", "admin"), ("backup", str(tmp_path / "b.json")),
                    ("period", "reopen", "2025", "--reason", "x")):
        assert desk.run("--user", "anna", *command, password=PW) == 1, command
    assert not (tmp_path / "b.json").exists()


def test_everyone_can_change_their_own_password_only(desk, capsys):
    desk.passwords(PW, "a new long password", "a new long password")
    assert desk.run("--user", "vera", "users", "password", "vera") == 0
    assert desk.run("--user", "vera", "users", "password", "boss", password="a new long password") == 1
    # a token alone is not enough: it asks for the current password
    desk.monkeypatch.setenv("RISKMESH_TOKEN", token(desk, "anna"))
    assert desk.run("users", "password", "anna", password="wrong") == 1


def test_the_first_administrator_needs_no_login_but_the_second_does(tmp_path, monkeypatch):
    desk = Desk(tmp_path, monkeypatch)
    desk.passwords(PW, PW)
    assert desk.run("users", "create-admin", "boss") == 0
    assert desk.run("--user", "boss", "users", "create-admin", "eve", password="not the password") == 1


def test_single_sign_on_only_needs_a_token(tmp_path, monkeypatch, capsys):
    desk = Desk(tmp_path, monkeypatch, "oidc")
    with open(desk.config, "a", encoding="utf-8") as f:
        f.write('[auth.oidc]\nissuer = "https://idp.example"\nclient_id = "rm"\n')
    assert desk.run("risks") == 1
    assert "single sign-on only" in capsys.readouterr().err


def test_a_sandbox_uses_the_users_of_its_workspace(desk, capsys):
    assert desk.run("--user", "anna", "sandbox", "create", "What if", "--copy", password=PW) == 0
    assert desk.run("-w", "default~what-if", "--user", "vera", "risks", password=PW) == 0
    assert "Fire" in capsys.readouterr().out
    assert desk.run("-w", "default~what-if", "--user", "vera", "risks", password="wrong") == 1
    assert desk.run("--user", "vera", "sandbox", "archive", "what-if", password=PW) == 1    # not its owner
    assert desk.run("--user", "anna", "sandbox", "archive", "what-if", password=PW) == 0


def test_without_login_the_command_line_is_as_before(tmp_path, monkeypatch, capsys):
    desk = Desk(tmp_path, monkeypatch, "none")
    desk.terminal(False)
    assert desk.run("risks") == 0


# -- segregation of duties when nobody signs in ---------------------------------------

def test_two_names_on_one_computer_login_are_one_person(desk):
    assert person_behind("Anna (login abc)") == person_behind("Bob (login ABC)") == person_behind("abc")
    svc = desk.service()
    with svc.repo:
        with svc.context(actor="Anna (login abc)"):
            finding = svc.create_finding("Weak passwords", "2026-01-10")
        with svc.context(actor="Bob (login abc)"), pytest.raises(PermissionDenied, match="Segregation"):
            svc.update_finding(finding.id, status="CLOSED")
        with svc.context(actor="Bob (login bob)"):
            assert svc.update_finding(finding.id, status="CLOSED").status == "CLOSED"
