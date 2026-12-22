"""What RiskMesh trusts of the identity provider's metadata, and what it logs (report 5, RM-OPS-001/004)."""

import logging

import httpx
import pytest
from coremesh import oidc as core_oidc

from riskmesh.config import Settings, is_secure_url, load_settings
from riskmesh.domain.errors import AuthenticationError
from riskmesh.presentation import oidc

ISSUER = "https://idp.example.com/tenant/v2.0"
GOOD = {"issuer": ISSUER, "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token", "jwks_uri": "https://idp.example.com/keys"}


def client(issuer=ISSUER, metadata=None, monkeypatch=None) -> oidc.OidcClient:
    c = oidc.OidcClient(Settings(backend="memory", auth_mode="oidc", oidc_issuer=issuer, oidc_client_id="rm"))
    if metadata is not None:
        c._http_get = lambda url: dict(metadata)          # type: ignore[method-assign]
    return c


@pytest.mark.parametrize("url, secure", [
    ("https://idp.example.com", True), ("http://127.0.0.1:8080/realms/x", True), ("http://localhost:8080", True),
    ("http://[::1]:9000", True), ("http://kc.localhost", True),
    ("http://idp.example.com", False), ("http://localhost.example.com", False), ("ftp://idp.example.com", False),
    ("https://", False), ("idp.example.com", False), ("", False), (None, False), ("http://[bad", False),
])
def test_secure_urls(url, secure):
    assert is_secure_url(url) is secure


def test_the_issuer_must_be_https(tmp_path):
    with pytest.raises(ValueError, match="https"):
        client("http://idp.example.com/tenant")
    config = tmp_path / "riskmesh.toml"
    config.write_text('[auth]\nmode = "oidc"\n[auth.oidc]\nissuer = "http://idp.example.com"\nclient_id = "rm"\n',
                      encoding="utf-8")
    with pytest.raises(ValueError, match="https"):
        load_settings(str(config))
    assert client("http://127.0.0.1:8080/realms/dev")   # a provider on this computer, for development


def test_metadata_with_the_configured_issuer_is_used():
    assert client(metadata=GOOD).discovery()["issuer"] == ISSUER
    assert client(ISSUER + "/", metadata=GOOD).discovery()   # a trailing slash may differ
    assert client(metadata={**GOOD, "issuer": ISSUER + "/"}).discovery()["issuer"] == ISSUER + "/"


@pytest.mark.parametrize("change", [
    {"issuer": "https://evil.example.com/tenant/v2.0"},
    {"issuer": "https://idp.example.com/other/v2.0"},
    {"issuer": "https://idp.example.com/tenant/v2.0/x"},
    {"issuer": None},
    {"authorization_endpoint": "http://idp.example.com/authorize"},
    {"token_endpoint": "http://idp.example.com/token"},
    {"jwks_uri": "http://idp.example.com/keys"},
    {"jwks_uri": None},
])
def test_metadata_that_disagrees_is_refused(change, caplog):
    c = client(metadata={**GOOD, **change})
    with pytest.raises(AuthenticationError, match="could not be used"):
        c.discovery()
    with pytest.raises(AuthenticationError):   # not remembered: tried again next time
        c.begin()
    assert c._discovery is None


def test_a_login_against_other_metadata_is_refused_in_the_app(idp, monkeypatch):
    """The whole flow: with a foreign issuer in the metadata the callback ends in an error, not a session."""
    from fastapi.testclient import TestClient

    from riskmesh.presentation.api import create_app
    from riskmesh.services import RiskService
    from riskmesh.storage import MemoryRepository
    original = oidc.OidcClient._http_get

    def other(self, url):
        found = original(self, url)
        return {**found, "issuer": "https://evil.example.com/"} if url.endswith("openid-configuration") else found
    monkeypatch.setattr(oidc.OidcClient, "_http_get", other)
    app = create_app(RiskService(MemoryRepository()), Settings(backend="memory", auth_mode="oidc",
                                                               oidc_issuer=ISSUER, oidc_client_id="rm-client"))
    r = TestClient(app).get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 401 and "could not be used" in r.json()["detail"]


# -- the log -------------------------------------------------------------------------------------

def answer(status, body=None, text=None):
    def send(*args, **kwargs):
        content = text.encode() if text is not None else None
        return httpx.Response(status, json=body if text is None else None, content=content,
                              request=httpx.Request("POST", "https://idp.example.com/token"))
    return send


@pytest.mark.parametrize("body, text, logged", [
    ({"error": "invalid_grant", "error_description": "code SECRET-CODE for client_secret s3cr3t"}, None,
     "error invalid_grant"),
    ({"error": "<script>SECRET-CODE</script>"}, None, "error (not given)"),
    (None, "SECRET-CODE s3cr3t: not json", "error (not given)"),
])
def test_a_refusal_is_logged_without_the_providers_answer(monkeypatch, caplog, body, text, logged):
    monkeypatch.setattr(httpx, "post", answer(400, body, text))
    with caplog.at_level(logging.WARNING, logger=core_oidc.log.name):
        with pytest.raises(AuthenticationError, match="refused"):
            client()._http_post("https://idp.example.com/token", {"code": "SECRET-CODE"})
    assert logged in caplog.text
    assert "SECRET-CODE" not in caplog.text and "s3cr3t" not in caplog.text


def test_unreachable_or_garbled_providers(monkeypatch, caplog):
    def down(*args, **kwargs):
        raise httpx.ConnectError("connection refused by 10.0.0.1 SECRET")
    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(httpx, "post", down)
    with caplog.at_level(logging.WARNING, logger=core_oidc.log.name):
        with pytest.raises(AuthenticationError, match="could not be used"):
            client()._http_get(ISSUER + "/.well-known/openid-configuration")
        with pytest.raises(AuthenticationError, match="could not be reached"):
            client()._http_post("https://idp.example.com/token", {})
    assert "ConnectError" in caplog.text and "SECRET" not in caplog.text

    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(
        200, content=b"<html>SECRET</html>", request=httpx.Request("GET", ISSUER)))
    with caplog.at_level(logging.WARNING, logger=core_oidc.log.name):
        with pytest.raises(AuthenticationError):
            client()._http_get(ISSUER + "/.well-known/openid-configuration")
    assert "SECRET" not in caplog.text
