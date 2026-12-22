"""
Refuses requests for a Host this server does not answer to (DNS rebinding), and changes from other web
sites, while login is off (coremesh.http.host_check). Only loopback addresses, `localhost` (and
`*.localhost`) and the names in `[api] allowed_hosts` are answered; a change from an origin that is not
local, not an allowed host and not in `[api] cors_origins` is refused.
"""

from typing import Iterable

from coremesh.http import host_check as _core
from coremesh.http.host_check import UNSAFE, host_name, is_local, origin_allowed

WRONG_HOST = ("This server only answers to localhost while login is off. Turn login on, or add the name to "
              "[api] allowed_hosts (RISKMESH_ALLOWED_HOSTS).")
WRONG_ORIGIN = ("A change from another web site is refused while login is off. Add its origin to "
                "[api] cors_origins if it should reach this API.")


class HostCheckMiddleware(_core.HostCheckMiddleware):
    def __init__(self, app, allowed: Iterable[str] = (), cors_origins: Iterable[str] = ()):
        super().__init__(app, allowed, cors_origins, WRONG_HOST, WRONG_ORIGIN)


__all__ = ["UNSAFE", "WRONG_HOST", "WRONG_ORIGIN", "HostCheckMiddleware", "host_name", "is_local", "origin_allowed"]
