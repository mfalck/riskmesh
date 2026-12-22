"""Limits the size of a request while it is being received (coremesh.http.body_limit)."""

from coremesh.http.body_limit import DEFAULT_BYTES, BodyLimitMiddleware

__all__ = ["DEFAULT_BYTES", "BodyLimitMiddleware"]
