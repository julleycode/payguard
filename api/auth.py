"""API key check for the dashboard API."""

import hmac
import os

from fastapi import Header, HTTPException


def key_is_valid(x_api_key: str | None, authorization: str | None) -> bool:
    """False when no key is configured."""
    expected = os.getenv("PAYGUARD_API_KEY", "")
    given = x_api_key or ""
    if not given and authorization and authorization.lower().startswith("bearer "):
        given = authorization[7:]
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


async def require_api_key(
    x_api_key: str | None = Header(None), authorization: str | None = Header(None)
):
    """Open only when no key is configured, which startup allows in testnet mode alone."""
    if os.getenv("PAYGUARD_API_KEY") and not key_is_valid(x_api_key, authorization):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
