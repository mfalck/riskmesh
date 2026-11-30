"""
Security headers on every response. The API returns data and printable reports, never pages with
scripts; the interactive documentation (/docs) is the exception and has no Content-Security-Policy.
"""

from typing import Dict

HEADERS: Dict[bytes, bytes] = {
    b"x-content-type-options": b"nosniff",
    b"x-frame-options": b"DENY",
    b"referrer-policy": b"no-referrer",
    b"cache-control": b"no-store",
}
CSP = (b"default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; "
       b"frame-ancestors 'none'")
DOCS = ("/docs", "/redoc", "/docs/oauth2-redirect")


class SecurityHeadersMiddleware:

    def __init__(self, app, docs: bool):
        self.app = app
        self.docs = docs

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(HEADERS)
        if not (self.docs and scope["path"].endswith(DOCS)):
            headers[b"content-security-policy"] = CSP

        async def with_headers(message):
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                message = {**message, "headers": [*message.get("headers", []),
                                                  *((k, v) for k, v in headers.items() if k not in present)]}
            await send(message)

        await self.app(scope, receive, with_headers)
