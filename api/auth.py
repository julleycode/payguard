"""API key check for the dashboard API."""

import hmac
import os

from fastapi import Header, HTTPException


async def require_api_key(
    x_api_key: str | None = Header(None), authorization: str | None = Header(None)
):
    """Open only when no key is configured, which startup allows in testnet mode alone."""
    expected = os.getenv("PAYGUARD_API_KEY", "")
    if not expected:
        return
    given = x_api_key or ""
    if not given and authorization and authorization.lower().startswith("bearer "):
        given = authorization[7:]
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
