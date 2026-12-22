"""
Security headers on every response (coremesh.http.headers). The API returns data and printable reports,
never pages with scripts; the interactive documentation (/docs) is the exception and has no
Content-Security-Policy.
"""

from coremesh.http.headers import CSP, DOCS, HEADERS, SecurityHeadersMiddleware

__all__ = ["CSP", "DOCS", "HEADERS", "SecurityHeadersMiddleware"]
