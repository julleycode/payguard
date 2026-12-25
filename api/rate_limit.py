"""Per-client request limit. Plain ASGI, so it does not buffer the live stream."""

import math
import time

from fastapi.responses import JSONResponse

from api.auth import key_is_valid
from db.database import SERVERLESS

WINDOW = 60
MAX_CLIENTS = 50_000


class RateLimitMiddleware:
    """Fixed one-minute windows per client IP, counted per process.

    /health and requests with a valid API key are exempt: all dashboard users reach the API
    through one server and would otherwise share a single limit.
    """

    def __init__(self, app, per_minute: int):
        self.app = app
        self.per_minute = per_minute
        self.window = 0
        self.counts: dict[str, int] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or self.per_minute <= 0 or self._exempt(scope):
            return await self.app(scope, receive, send)

        now = time.time()
        if int(now // WINDOW) != self.window:
            self.window = int(now // WINDOW)
            self.counts = {}
        client = scope["client"][0] if scope.get("client") else "unknown"
        if SERVERLESS:  # Vercel sets this header itself, so a client cannot fake it
            client = dict(scope["headers"]).get(b"x-forwarded-for", b"unknown").decode("latin-1")
        if client not in self.counts and len(self.counts) >= MAX_CLIENTS:
            client = "overflow"  # bounded memory: the rest share one allowance
        self.counts[client] = self.counts.get(client, 0) + 1

        if self.counts[client] > self.per_minute:
            retry = math.ceil(WINDOW - now % WINDOW)
            response = JSONResponse(
                {"error": "rate_limited"}, status_code=429, headers={"Retry-After": str(retry)}
            )
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)

    @staticmethod
    def _exempt(scope) -> bool:
        if scope["path"] == "/health":
            return True
        headers = dict(scope["headers"])
        return key_is_valid(
            headers.get(b"x-api-key", b"").decode("latin-1"),
            headers.get(b"authorization", b"").decode("latin-1"),
        )
