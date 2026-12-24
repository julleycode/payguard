"""Read-only JSON-RPC calls to a blockchain node."""

import asyncio

import httpx

TIMEOUT = 10
RETRY_WAITS = (1, 2, 4)  # public nodes limit calls per second


class RpcError(Exception):
    pass


class RateLimited(RpcError):
    pass


async def batch(url: str, calls: list[tuple[str, list]]) -> list:
    """Results in the order of the calls. Raises RpcError unless every call succeeds."""
    body = [
        {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
        for i, (method, params) in enumerate(calls)
    ]
    for wait in RETRY_WAITS:
        try:
            return await _send(url, body)
        except RateLimited:
            await asyncio.sleep(wait)
    return await _send(url, body)


async def _send(url: str, body: list[dict]) -> list:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(url, json=body)
        if response.status_code == 429 or "limit reached" in response.text:
            raise RateLimited("node is rate limiting")
        results = {item["id"]: item["result"] for item in response.raise_for_status().json()}
        return [results[i] for i in range(len(body))]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        raise RpcError(f"RPC call failed: {e!r}") from e


def eth_call(to: str, data: str, block: int | str = "latest") -> tuple[str, list]:
    return "eth_call", [{"to": to, "data": data}, block if isinstance(block, str) else hex(block)]
