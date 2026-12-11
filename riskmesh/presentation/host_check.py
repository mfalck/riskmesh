"""
Refuses requests for a Host this server does not answer to (DNS rebinding).

Without login, a web page the user visits can point its own domain at 127.0.0.1
and then read and change the local API as if it were its own site: the browser
sees one origin, so neither CORS nor the same-origin rule stops it. What gives
it away is the Host header - the attacker's name, not this computer's. So when
login is off, only loopback addresses, `localhost` (and `*.localhost`) and the
names in `[api] allowed_hosts` are answered.

Any web page can also send a "simple" POST (a form, or text/plain) straight to
127.0.0.1 without asking first - the Host is then right. Some endpoints take no
JSON (actions, raw file uploads), so such a request would work. The browser
says where it comes from in the Origin header: a change from an origin that is
not local, not an allowed host and not in `[api] cors_origins` is refused.
Programs (the CLI, curl, scripts) send no Origin and are not affected.
"""

import ipaddress
from typing import Iterable
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

LOCAL_NAMES = {"localhost"}


def host_name(header: str) -> str:
    """The name or address in a Host header, without the port."""
    header = header.strip().lower()
    if header.startswith("["):                      # [::1]:8000
        return header[1:header.find("]")] if "]" in header else ""
    if header.count(":") == 1:                      # name:8000 (a bare IPv6 address has several colons)
        header = header.split(":", 1)[0]
    return header.rstrip(".")


def is_local(name: str, allowed: Iterable[str] = ()) -> bool:
    if not name:
        return False
    if name in LOCAL_NAMES or name.endswith(".localhost") or name in {a.lower() for a in allowed}:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def origin_allowed(origin: str, allowed: Iterable[str], cors_origins: Iterable[str]) -> bool:
    origin = origin.strip()
    if origin.rstrip("/") in {o.rstrip("/") for o in cors_origins}:
        return True
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https"):
        return False                                   # "null": a sandboxed frame or a local file
    return is_local(host_name(parts.netloc), allowed)


class HostCheckMiddleware:
    def __init__(self, app, allowed: Iterable[str] = (), cors_origins: Iterable[str] = ()):
        self.app = app
        self.allowed = [host_name(a) for a in allowed]
        self.cors_origins = list(cors_origins)

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        header = headers.get(b"host", b"").decode("latin-1")
        if not is_local(host_name(header), self.allowed):
            response = JSONResponse(status_code=421, content={
                "detail": "This server only answers to localhost while login is off. Turn login on, or add "
                          "the name to [api] allowed_hosts (RISKMESH_ALLOWED_HOSTS)."})
            return await response(scope, receive, send)
        origin = headers.get(b"origin")
        if (scope["type"] == "http" and scope["method"] in UNSAFE and origin is not None
                and not origin_allowed(origin.decode("latin-1"), self.allowed, self.cors_origins)):
            response = JSONResponse(status_code=403, content={
                "detail": "A change from another web site is refused while login is off. Add its origin to "
                          "[api] cors_origins if it should reach this API."})
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)
