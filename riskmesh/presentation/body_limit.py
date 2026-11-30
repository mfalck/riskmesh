"""
Limits the size of a request while it is being received, so a large one never gets into memory.

A path is only used to allow more than the ordinary limit. A path that is not recognised gets the
small limit, so a proxy prefix can never remove the protection.
"""

from typing import Dict

from fastapi import HTTPException
from starlette.responses import JSONResponse

DEFAULT_BYTES = 2_000_000


class BodyLimitMiddleware:

    def __init__(self, app, larger: Dict[str, int]):
        self.app = app
        self.larger = larger  # end of the path -> bytes

    def limit_for(self, path: str) -> int:
        return next((size for end, size in self.larger.items() if path.endswith(end)), DEFAULT_BYTES)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = self.limit_for(scope["path"])
        detail = f"The request is larger than {limit // 1_000_000} MB."
        declared = dict(scope.get("headers") or []).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            response = JSONResponse(status_code=413, content={"detail": detail}, headers={"Connection": "close"})
            return await response(scope, receive, send)
        received = 0

        async def limited():  # also when there is no (or a wrong) Content-Length
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise HTTPException(413, detail, headers={"Connection": "close"})
            return message

        await self.app(scope, limited, send)
