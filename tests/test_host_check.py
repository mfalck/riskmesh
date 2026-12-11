"""DNS rebinding: without login, the API answers only to localhost (report 1, RM-SEC-002)."""

import pytest
from fastapi.testclient import TestClient

from riskmesh.config import Settings
from riskmesh.presentation import host_check
from riskmesh.presentation.api import create_app
from riskmesh.services import RiskService
from riskmesh.storage import MemoryRepository


def client(host: str, **settings) -> TestClient:
    app = create_app(RiskService(MemoryRepository()), Settings(backend="memory", **settings))
    return TestClient(app, base_url=f"http://{host}")


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:8000", "192.168.1.10:8000",
                                  "localhost.attacker.example", "127.0.0.1.nip.io", "0.0.0.0:8000"])
def test_open_api_refuses_foreign_hosts(host):
    c = client(host, auth_mode="none")
    assert c.get("/api/risks").status_code == 421
    assert c.post("/api/risks", json={"name": "x"}).status_code == 421
    assert c.get("/health").status_code == 421


@pytest.mark.parametrize("host", ["localhost", "localhost:8000", "127.0.0.1:8000", "127.8.9.1", "[::1]:8000",
                                  "app.localhost:5173", "LOCALHOST."])
def test_open_api_answers_localhost(host):
    assert client(host, auth_mode="none").get("/api/risks").status_code == 200


def test_names_can_be_allowed_for_a_proxy():
    c = client("riskmesh.intern:443", auth_mode="none", allowed_hosts=["RiskMesh.intern"])
    assert c.get("/api/risks").status_code == 200
    assert client("other.intern", auth_mode="none", allowed_hosts=["riskmesh.intern"]).get("/api/risks").status_code == 421


def test_no_check_with_login_or_an_api_key():
    # with login or a key, a rebinding page has no credentials to use
    assert client("attacker.example", auth_mode="none", api_key="k").get(
        "/api/risks", headers={"X-API-Key": "k"}).status_code == 200
    assert client("riskmesh.example.com", auth_mode="local").get("/api/auth/config").status_code == 200


def test_missing_or_odd_host_headers():
    assert not host_check.is_local(host_check.host_name(""))
    assert host_check.host_name("[::1]:8000") == "::1" and host_check.host_name("::1") == "::1"
    assert host_check.host_name("Example.COM.:80") == "example.com"


# -- cross-site requests straight to 127.0.0.1 (report 1, RM-SEC-001) -------------------------

def test_simple_cross_site_posts_are_refused():
    c = client("127.0.0.1:8000", auth_mode="none")
    evil = {"Origin": "https://attacker.example"}
    # endpoints that take no JSON: an action, and a raw upload a form could send as text/plain
    assert c.post("/api/analysis/prepare", headers=evil).status_code == 403
    r = c.post("/api/findings/import?filename=f.csv", content=b"title\nx",
               headers={**evil, "Content-Type": "text/plain"})
    assert r.status_code == 403
    assert c.post("/api/risks", data={"name": "x"}, headers={"Origin": "null"}).status_code == 403
    assert c.delete("/api/risks/x", headers=evil).status_code == 403
    assert c.get("/api/risks", headers=evil).status_code == 200      # reading: CORS keeps the answer from it
    assert not c.get("/api/risks").json()


def test_own_and_configured_origins_and_programs_may_change():
    c = client("127.0.0.1:8000", auth_mode="none", cors_origins=["http://localhost:8080", "https://app.example/"])
    for origin in ("http://127.0.0.1:8000", "http://localhost:5173", "http://localhost:8080", "https://app.example"):
        assert c.post("/api/risks", json={"name": origin}, headers={"Origin": origin}).status_code != 403, origin
    assert c.post("/api/risks", json={"name": "cli"}).status_code != 403     # no Origin: not a browser
    assert c.post("/api/risks", json={"name": "x"}, headers={"Origin": "https://app.example.evil"}).status_code == 403
