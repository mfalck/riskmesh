"""Guessing passwords, single sign-on in the right browser, API tokens, and what is open without a login."""

import base64
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import pytest
from coremesh.http import attempts as a
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from riskmesh.config import Settings
from riskmesh.domain.errors import AuthenticationError, ConflictError
from riskmesh.domain.models import User
from riskmesh.presentation import cli, oidc
from riskmesh.presentation.api import create_app
from riskmesh.presentation.attempts import PATH_VARIABLE, AttemptLimiter
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository

PW = "correct horse battery"
ISSUER = "https://idp.example.com/tenant/v2.0"


def make(mode="local", svc=None, **extra):
    if svc is None:
        svc = RiskService(MemoryRepository())
        for name, role in (("admin", "admin"), ("vi", "viewer")):
            svc.create_user(name, role, PW)
    return svc, create_app(svc, Settings(backend="memory", auth_mode=mode, **extra))


# -- guessing passwords -----------------------------------------------------------------------------

def login(c, name, password):
    return c.post("/api/auth/login", json={"username": name, "password": password})


@pytest.mark.parametrize("other", [" admin", "admin\t", "ADMIN", "  Admin  "])
def test_spelling_a_name_differently_gives_no_new_attempts(other):
    c = TestClient(make()[1])
    assert [login(c, "admin", "wrong password").status_code for _ in range(5)] == [401] * 5
    r = login(c, other, PW)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    assert login(c, "vi", PW).status_code == 200  # other users are not affected


def test_workers_count_together(tmp_path, monkeypatch):
    monkeypatch.setenv(PATH_VARIABLE, str(tmp_path / "attempts.db"))
    svc, first = make()
    clients = [TestClient(first), TestClient(make(svc=svc)[1])]
    results = [login(clients[i % 2], "admin", "wrong password").status_code for i in range(7)]
    assert results == [401] * 5 + [429] * 2
    with sqlite3.connect(tmp_path / "attempts.db") as db:
        stored = str(db.execute("SELECT * FROM attempts").fetchall())
    assert "admin" not in stored and "testclient" not in stored  # no names or addresses in the file


def test_attempts_at_the_same_time_cannot_pass_the_limit_together(tmp_path):
    limiters = [AttemptLimiter(str(tmp_path / "x.db")) for _ in range(4)]

    def guess(i):
        try:
            return limiters[i % 4].begin("w", "admin", "10.0.0.1")
        except HTTPException as e:
            assert e.status_code == 429
            return None
    with ThreadPoolExecutor(12) as pool:
        allowed = [x for x in pool.map(guess, range(60)) if x]
    assert len(allowed) == a.PER_USER_AND_ADDRESS[0]
    for limiter in limiters:
        limiter.close()


def allowed(limiter, *args):
    try:
        limiter.begin(*args)
        return True
    except HTTPException:
        return False


def test_many_users_from_one_address_and_one_user_from_many_addresses():
    spray = AttemptLimiter()
    assert sum(allowed(spray, "w", f"user{i}", "10.0.0.1") for i in range(150)) == a.PER_ADDRESS[0]
    assert allowed(spray, "w", "user1", "10.0.0.2")
    assert not allowed(spray, "other workspace", "someone", "10.0.0.1")  # an address counts in all workspaces
    botnet = AttemptLimiter()
    assert sum(allowed(botnet, "w", "admin", f"10.0.1.{i}") for i in range(100)) == a.PER_USER[0]
    assert allowed(botnet, "other workspace", "admin", "10.0.2.1")  # another user, with the same name


def test_a_right_password_only_forgets_the_users_own_mistakes():
    limiter = AttemptLimiter()
    for i in range(60):  # someone with an account of their own cannot reset the limit for the address
        limiter.begin("w", f"user{i}", "10.0.0.1")
        limiter.succeeded(limiter.begin("w", "mallory", "10.0.0.1"))
    assert sum(allowed(limiter, "w", f"other{i}", "10.0.0.1") for i in range(150)) == a.PER_ADDRESS[0] - 60
    c = TestClient(make()[1])
    for _ in range(3):
        assert [login(c, "vi", "wrong password").status_code for _ in range(4)] == [401] * 4
        assert login(c, "vi", PW).status_code == 200


def test_attempts_expire_and_are_deleted(monkeypatch):
    limiter, now = AttemptLimiter(), [time.time()]
    monkeypatch.setattr(a.time, "time", lambda: now[0])
    assert [allowed(limiter, "w", "admin", "10.0.0.1") for _ in range(6)] == [True] * 5 + [False]
    now[0] += 61
    assert allowed(limiter, "w", "admin", "10.0.0.1")
    now[0] += a.KEEP_SECONDS + 1
    assert allowed(limiter, "w", "x", "10.0.0.9")
    assert limiter._db.execute("SELECT count(*) FROM attempts").fetchone() == (3,)
    now[0] -= 100_000  # the clock was set back: old attempts do not lock anyone out for days
    assert allowed(limiter, "w", "admin", "10.0.0.1")


@pytest.mark.parametrize("host,expected", [("10.0.0.1", "10.0.0.1"), ("2001:db8:1:2:3::4", "2001:db8:1:2::/64"),
                                           ("::ffff:10.0.0.1", "10.0.0.1"), ("testclient", "testclient"), ("", "")])
def test_ipv6_addresses_count_per_network(host, expected):
    assert a.network(host) == expected


def test_guessing_the_current_password_with_a_stolen_token_is_limited():
    svc, app = make()
    c = TestClient(app)
    h = {"Authorization": f"Bearer {login(c, 'vi', PW).json()['token']}"}
    codes = [c.post("/api/auth/password", json={"current_password": f"guess {i}", "new_password": "a new password"},
                    headers=h).status_code for i in range(7)]
    assert codes == [401] * 5 + [429] * 2
    assert svc.authenticate("vi", PW)  # not changed


def test_very_long_input_is_refused_before_any_work():
    c = TestClient(make()[1])
    assert login(c, "vi", "x" * 1025).status_code == 422 and login(c, "x" * 201, PW).status_code == 422


# -- users and API tokens ------------------------------------------------------------------------------

def test_lookalike_names_are_refused_but_existing_ones_still_work():
    svc, _ = make()
    with pytest.raises(ConflictError):
        svc.create_user("ADMIN", "viewer", PW)
    assert svc.upsert_external_user("iss|1", "Vi", "viewer").username == "Vi2"
    old = User(username="VI", role="viewer")  # from an earlier version
    svc.repo.save(old)
    assert svc.update_user(old.id, role="editor").role == "editor"


@pytest.mark.parametrize("own", [True, False])
def test_a_password_change_says_how_many_api_tokens_still_work(own):
    svc, app = make()
    c = TestClient(app)
    users = {u.username: u.id for u in svc.list_users()}
    api_token = svc.issue_token(users["vi"], "api", "script")[0]
    svc.issue_token(users["vi"], "api", "expired", hours=-1)
    svc.revoke_token(svc.issue_token(users["vi"], "api", "revoked")[1].id)
    password = PW

    def change(new, **extra):
        if own:
            h = {"Authorization": f"Bearer {login(c, 'vi', password).json()['token']}"}
            return c.post("/api/auth/password", json={"current_password": password, "new_password": new, **extra},
                          headers=h).json()
        h = {"Authorization": f"Bearer {login(c, 'admin', PW).json()['token']}"}
        return c.put(f"/api/users/{users['vi']}/password", json={"password": new, **extra}, headers=h).json()

    assert change("the second password") == {"ok": True, "api_tokens_active": 1}
    assert svc.resolve_token(api_token)
    password = "the second password"
    assert change("the third password", revoke_api_tokens=True)["api_tokens_active"] == 0
    assert svc.resolve_token(api_token) is None
    assert "API token 'script' revoked" in [e.details for e in svc.list_audit()]
    assert svc.verify_audit()["ok"]


def test_new_api_tokens_expire_unless_asked_not_to():
    svc, app = make()
    c = TestClient(app)
    h = {"Authorization": f"Bearer {login(c, 'admin', PW).json()['token']}"}
    url = f"/api/users/{svc.list_users()[0].id}/tokens"
    expires = [c.post(url, json={"name": "t", **days}, headers=h).json()["expires_at"]
               for days in ({}, {"days": 1}, {"days": None})]
    assert expires[0] > expires[1] and expires[2] is None
    for days, text in (([], "expires 20"), (["--days", "0"], "does not expire")):
        args = cli.build_parser().parse_args(["users", "token", "vi", *days])
        assert (args.days == 365) == (not days) and text


# -- single sign-on ----------------------------------------------------------------------------------------

SSO = {"oidc_issuer": ISSUER, "oidc_client_id": "rm-client"}
START = "0123456789abcdef0123456789abcdef"


def begin(client, idp, **params):
    r = client.get("/api/auth/oidc/login", params=params, follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    idp["nonce"] = q["nonce"][0]
    return r, q["state"][0]


def finish(client, state, **params):
    r = client.get("/api/auth/oidc/callback", params={"code": "good-code", "state": state, **params}, follow_redirects=False)
    assert r.headers["location"].startswith("http://localhost:8080/login#")
    return {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).fragment).items()}, r


def test_nobody_can_finish_their_login_in_another_browser(idp):
    svc, app = make("oidc", **SSO)
    attacker, victim = TestClient(app), TestClient(app)
    _, state = begin(attacker, idp, start=START)
    answer, _ = finish(victim, state)
    assert set(answer) == {"error"} and "not started in this browser" in answer["error"]
    begin(victim, idp, start="f" * 32)  # also not when the victim has a login of its own under way
    assert set(finish(victim, state)[0]) == {"error"}
    assert not [u for u in svc.list_users() if u.auth_source == "oidc"]


def test_a_login_can_be_finished_by_another_worker_and_only_once(idp):
    svc, first = make("oidc", **SSO)
    _, second = make("oidc", svc=svc, **SSO)
    browser = TestClient(first)
    _, state = begin(browser, idp, start=START)
    other = TestClient(second, cookies=browser.cookies)
    answer, r = finish(other, state)
    assert answer["start"] == START and answer["workspace"] == "default" and svc.resolve_token(answer["token"])
    assert "riskmesh-login=" in r.headers["set-cookie"] and "Max-Age=0" in r.headers["set-cookie"]
    other.cookies.clear()  # what the browser does with that
    assert set(finish(other, state)[0]) == {"error"}


@pytest.mark.parametrize("redirect,name,secure", [
    ("https://api.example/api/auth/oidc/callback", "__Host-riskmesh-login", True),
    ("http://127.0.0.1:8000/api/auth/oidc/callback", "riskmesh-login", False)])
def test_the_cookie_is_protected(idp, redirect, name, secure):
    _, app = make("oidc", oidc_redirect_uri=redirect, **SSO)
    cookie = begin(TestClient(app), idp)[0].headers["set-cookie"]
    assert cookie.startswith(name + "=") and "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/" in cookie
    assert ("Secure" in cookie) == secure and "Domain" not in cookie and f"Max-Age={oidc.STATE_TTL}" in cookie


def test_a_start_value_is_only_passed_on_when_it_is_one(idp):
    _, app = make("oidc", **SSO)
    for start in ("", "short", "x" * 101, "a" * 20 + "&token=evil", "a" * 20 + "\n"):
        c = TestClient(app)
        _, state = begin(c, idp, start=start)
        assert "start" not in finish(c, state)[0]


def cookie(**changes):
    login = {"state": "s" * 20, "nonce": "n", "verifier": "v", "created": time.time(), **changes}
    return base64.urlsafe_b64encode(json.dumps(login).encode()).decode()


@pytest.mark.parametrize("value", [
    None, "", "junk", "e30=", cookie(extra=1), cookie(nonce=None), cookie(nonce=""), cookie(created="x"),
    cookie(created=float("nan")), lambda: cookie(created=time.time() - 601), lambda: cookie(created=time.time() + 600),
    cookie(state=""), cookie(state="other"), base64.urlsafe_b64encode(b"[1]").decode(), "æ"])
def test_a_cookie_that_cannot_be_used(value):
    # the times are taken when the test runs: a long suite runs it more than 10 minutes after collecting it
    value = value() if callable(value) else value
    with pytest.raises(AuthenticationError):
        oidc.PendingLogin.from_cookie(value, "s" * 20)
    with pytest.raises(AuthenticationError):
        oidc.PendingLogin.from_cookie(cookie(state=""), None)
    assert oidc.PendingLogin.from_cookie(cookie(), "s" * 20).nonce == "n"


def test_text_from_the_address_is_never_shown(idp):
    _, app = make("oidc", **SSO)
    text = "Call us on 12345678"
    answer, _ = finish(TestClient(app), "x", error=text, error_description=text)
    assert text not in json.dumps(answer)
    c = TestClient(app)
    _, state = begin(c, idp, start=START)
    answer, _ = finish(c, state, error=text, error_description=text)
    assert text not in json.dumps(answer) and "cancelled or refused" in answer["error"] and answer["start"] == START


def test_a_token_that_does_not_name_its_key(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa
    jwt = pytest.importorskip("jwt")

    def jwk(kid):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
        return {**jwt.algorithms.RSAAlgorithm.to_jwk(key, as_dict=True), "kid": kid, "alg": "RS256"}
    keys = [jwk("a"), jwk("b")]
    client = oidc.OidcClient(Settings(**SSO))
    monkeypatch.setattr(client, "discovery", lambda: {"jwks_uri": "x"})
    monkeypatch.setattr(client, "_http_get", lambda url: {"keys": keys})
    assert client._signing_key("b").public_numbers() == jwt.PyJWK(keys[1]).key.public_numbers()
    for kid in (None, "c"):
        with pytest.raises(AuthenticationError):
            client._signing_key(kid)
    keys.pop()
    client._jwks = None
    assert client._signing_key(None)


# -- what is open without a login ----------------------------------------------------------------------------

def test_open_pages_say_nothing_about_the_installation():
    for mode, docs, shown in (("local", None, False), ("local", True, True), ("none", None, True), ("none", False, False)):
        _, app = make(mode, api_docs=docs)
        c = TestClient(app)
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert c.get(path).status_code == (200 if shown else 404), (mode, docs, path)
        assert (c.get("/health").json() == {"status": "ok"}) == (mode == "local")
        assert len(app.openapi()["paths"]) > 100


def test_the_api_page_can_sign_in_with_a_token_only_when_there_is_a_login():
    for mode, shown in (("local", True), ("none", False)):
        _, app = make(mode, api_docs=True)
        spec = app.openapi()
        assert ("HTTPBearer" in spec.get("components", {}).get("securitySchemes", {})) == shown
        assert ("security" in spec["paths"]["/api/risks"]["get"]) == shown
        assert "security" not in spec["paths"]["/api/auth/login"]["post"]


def test_every_answer_has_security_headers():
    _, app = make(api_docs=True, cors_origins=["http://web.example"])
    c = TestClient(app, raise_server_exceptions=False)
    for method, path in (("GET", "/health"), ("GET", "/api/risks"), ("GET", "/nothing"), ("POST", "/api/auth/login"),
                         ("OPTIONS", "/api/risks")):
        r = c.request(method, path, headers={"Origin": "http://web.example", "Access-Control-Request-Method": "GET"})
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY", path
        assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
        assert "default-src 'none'" in r.headers["content-security-policy"], path
    assert "content-security-policy" not in c.get("/docs").headers


@pytest.mark.parametrize("key,expected", [(None, 401), ("", 401), ("wrong", 401), ("secret æ", 401), ("secret", 200)])
def test_the_api_key(key, expected):
    _, app = make("none", api_key="secret")
    headers = {} if key is None else {"X-API-Key": key.encode("utf-8")}
    assert TestClient(app).get("/api/persons", headers=headers).status_code == expected


def test_serving_without_login_to_the_network_is_refused_or_warned(monkeypatch, capsys):
    import os

    import uvicorn
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kw: seen.update(kw, folder=os.path.dirname(os.environ[PATH_VARIABLE]),
                                                                       existed=os.path.isdir(os.path.dirname(os.environ[PATH_VARIABLE]))))
    for name in (PATH_VARIABLE, "RISKMESH_BACKEND", "RISKMESH_CONFIG"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setenv("RISKMESH_BACKEND", "memory")
    monkeypatch.delenv("RISKMESH_API_KEY", raising=False)
    monkeypatch.delenv("RISKMESH_ALLOW_OPEN", raising=False)
    for host, mode, warned in (("127.0.0.1", "none", False), ("127.0.0.2", "none", False), ("::1", "none", False),
                               ("0.0.0.0", "local", False)):
        monkeypatch.setenv("RISKMESH_AUTH_MODE", mode)
        assert cli.main(["serve", "--host", host]) == 0
        assert ("WARNING: login is off" in capsys.readouterr().err) == warned
        assert seen["existed"] and not os.path.exists(seen["folder"])

    # RM-SEC-004: without login, a server others can reach is refused - unless asked for
    monkeypatch.setenv("RISKMESH_AUTH_MODE", "none")
    seen.clear()
    for host in ("0.0.0.0", "::", "192.168.1.10", "riskmesh.example"):
        assert cli.main(["serve", "--host", host]) == 1
        assert "RISKMESH_ALLOW_OPEN" in capsys.readouterr().err and not seen
    monkeypatch.setenv("RISKMESH_ALLOW_OPEN", "1")      # e.g. a proxy in front does the login
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 0
    assert "WARNING: login is off" in capsys.readouterr().err
    monkeypatch.delenv("RISKMESH_ALLOW_OPEN")
    monkeypatch.setenv("RISKMESH_API_KEY", "secret")    # an API key protects it
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 0
    assert "by anyone with the API key" in capsys.readouterr().err
