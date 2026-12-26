"""
Every route of the API, with the role it needs. A route that is not marked with @needs gets the default
(viewer to read, editor to change), which is wrong for anything that only an administrator should do. So a new
or changed route fails here until its role is in tests/data/api_roles.txt: whoever adds it decides.

To update the list after deciding: py -m tests.test_api_roles
"""

from pathlib import Path

from riskmesh.config import Settings
from riskmesh.presentation import api
from riskmesh.services.risk_service import RiskService
from riskmesh.storage import MemoryRepository

LIST = Path(__file__).parent / "data" / "api_roles.txt"
OPEN = "open"   # the /api/auth routes: they are how one signs in


def _all(routes):
    """The routes, also inside included routers (FastAPI keeps those apart since 0.165)."""
    for route in routes:
        inner = getattr(route, "effective_route_contexts", None)
        if callable(inner):
            yield from inner()
        else:
            yield route


def roles():
    app = api.create_app(RiskService(MemoryRepository()), Settings(backend="memory", api_key=None))
    out = set()
    for route in _all(app.routes):
        path = getattr(route, "path", "")
        if not path.startswith("/api"):
            continue
        for method in sorted(getattr(route, "methods", None) or ()):
            if method in ("HEAD", "OPTIONS"):
                continue
            role = OPEN if path.startswith("/api/auth/") else api.required_role(method, route.endpoint)
            out.add(f"{method:<6} {path:<70} {role}")
    return sorted(out)


def test_every_route_has_a_role_someone_chose():
    listed = [line for line in LIST.read_text(encoding="utf-8").splitlines() if line.strip()]
    now = roles()
    added, gone = sorted(set(now) - set(listed)), sorted(set(listed) - set(now))
    assert not added and not gone, (
        "The API's routes or their roles changed. Check the role of each (mark admin routes with @needs('admin')), "
        "then run `py -m tests.test_api_roles`.\nNew or changed:\n  " + "\n  ".join(added)
        + "\nNo longer so:\n  " + "\n  ".join(gone))


def test_the_administration_routes_need_an_administrator():
    lines = roles()
    assert len(lines) > 200   # an empty list would pass without checking anything
    for line in lines:
        method, path, role = line.split()
        if path.startswith(("/api/users", "/api/tokens", "/api/audit/anchor", "/api/backup", "/api/restore")) \
                and method != "GET":
            assert role == "admin", line


if __name__ == "__main__":
    LIST.write_text("\n".join(roles()) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {LIST}")
