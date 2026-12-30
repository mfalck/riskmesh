"""
Shared fixtures. Every test that uses `repo` or `svc` runs once per backend.

PostgreSQL and Neo4j tests run only when a test database is configured
(the CI workflow starts both as services):
  RISKMESH_TEST_POSTGRES_URL   e.g. postgresql+psycopg://riskmesh:pw@localhost:5432/riskmesh_test
  RISKMESH_TEST_NEO4J_URI, RISKMESH_TEST_NEO4J_USER, RISKMESH_TEST_NEO4J_PASSWORD
WARNING: these tests delete all RiskMesh data in those databases.
"""

import gc
import os
import sys
import time

import pytest

from riskmesh.services import RiskService
from riskmesh.storage import JsonRepository, MemoryRepository

BACKENDS = ["memory", "json", "sql", "postgres", "neo4j"]


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    """
    Frees the windows of a desktop test in this thread. A window and its pages refer to each other, so only
    the garbage collector frees them, and it runs in whichever thread happens to start it. When that was a
    thread of a later API test, Qt objects were deleted outside Qt's own thread, and the process crashed.
    """
    result = yield           # the test is over, and pytest has let go of its fixtures
    if "PySide6.QtWidgets" in sys.modules and "riskmesh.gui" in item.path.read_text(encoding="utf-8"):
        gc.collect()
    return result


@pytest.fixture(autouse=True)
def quick_closing(request, monkeypatch):
    """
    Closing a period simulates at least 4 million years, so most tests use a few thousand instead.
    That is far too few to be certain of anything, so nothing has to be accepted (tests about
    accepting set MUST_ACCEPT again). Modules with REAL_CLOSING = True use the released method.

    The released control may stop 1 closing in 10,000 by chance. The tests close many periods in
    each CI run, with new risk ids and so new random numbers each time, and one was stopped although the engines
    agreed. The level here is so low that only a real disagreement stops a test.
    """
    if getattr(request.module, "REAL_CLOSING", False):
        return
    from riskmesh.domain import closing
    for name, value in (("BLOCK_YEARS", 2_000), ("STAGES", (3,)), ("MUST_ACCEPT", ()), ("CONTROL_BLOCKS", 2),
                        ("CONTROL_LEVEL", 1e-9)):
        monkeypatch.setattr(closing, name, value)


@pytest.fixture(autouse=True)
def close_any_period(request, monkeypatch):
    """Most tests close fixed periods whatever the date is; closing early or late asks for no reason there."""
    from riskmesh.services import closing
    monkeypatch.setattr(closing, "ODD_TIMES_NEED_A_REASON", getattr(request.module, "ODD_TIMES", False))


@pytest.fixture(autouse=True)
def testclient_is_local(monkeypatch):
    """Starlette's TestClient sends Host: testserver; the open API answers only to localhost (host_check.py)."""
    from coremesh.http import host_check
    monkeypatch.setattr(host_check, "LOCAL_NAMES", host_check.LOCAL_NAMES | {"testserver"})


@pytest.fixture(autouse=True)
def forget_remembered_figures():
    """Each test calculates its own figures: the memory of heavy results (services/memo.py) is per process."""
    from riskmesh.services.memo import MEMO
    MEMO.clear()


@pytest.fixture(autouse=True)
def forget_the_currency(monkeypatch):
    """The command line keeps the currency of the workspace it opened: one test's must not show in the next."""
    from riskmesh.presentation import cli
    monkeypatch.setattr(cli, "CURRENCY", "")


@pytest.fixture(params=BACKENDS)
def repo(request, tmp_path):
    kind = request.param
    if kind == "memory":
        r = MemoryRepository()
    elif kind == "json":
        r = JsonRepository(str(tmp_path / "data.json"))
    elif kind == "sql":
        from riskmesh.storage.sql_store import SqlRepository
        r = SqlRepository(f"sqlite:///{tmp_path / 'data.db'}")
    elif kind == "postgres":
        url = os.environ.get("RISKMESH_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("set RISKMESH_TEST_POSTGRES_URL to test PostgreSQL")
        from riskmesh.storage.sql_store import SqlRepository
        r = SqlRepository(url)
    else:
        uri = os.environ.get("RISKMESH_TEST_NEO4J_URI")
        if not uri:
            pytest.skip("set RISKMESH_TEST_NEO4J_URI to test the Neo4j backend")
        from riskmesh.storage.neo4j_store import Neo4jRepository
        r = Neo4jRepository(uri, os.environ.get("RISKMESH_TEST_NEO4J_USER", "neo4j"),
                            os.environ["RISKMESH_TEST_NEO4J_PASSWORD"])
    r.clear()
    yield r
    r.close()


@pytest.fixture
def svc(repo):
    return RiskService(repo)


# -- a fake OpenID Connect provider (single sign-on tests) -----------------------------

ISSUER = "https://idp.example.com/tenant/v2.0"


@pytest.fixture
def idp(monkeypatch):
    jwt = pytest.importorskip("jwt")
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk.update(kid="k1", use="sig", alg="RS256")
    state = {"claims": {}}

    def http_get(self, url):
        if url.endswith("/.well-known/openid-configuration"):
            return {"issuer": ISSUER, "authorization_endpoint": "https://idp.example.com/authorize",
                    "token_endpoint": "https://idp.example.com/token", "jwks_uri": "https://idp.example.com/keys"}
        return {"keys": [jwk]}

    def http_post(self, url, data):
        assert data["code"] == "good-code" and data["code_verifier"]
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": "rm-client", "sub": "user-123", "iat": now, "exp": now + 300,
                  "nonce": state["nonce"], "preferred_username": "martin@example.com", "name": "Martin",
                  **state["claims"]}
        return {"id_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})}

    from riskmesh.presentation import oidc
    monkeypatch.setattr(oidc.OidcClient, "_http_get", http_get)
    monkeypatch.setattr(oidc.OidcClient, "_http_post", http_post)
    return state
