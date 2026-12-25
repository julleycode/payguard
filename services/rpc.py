"""Read-only JSON-RPC calls to a blockchain node."""

import asyncio

import httpx

TIMEOUT = 10
RETRY_WAITS = (1, 2, 4)  # public nodes limit calls per second
# One address can stand for many nodes, and the one that answers may lag a block behind
BEHIND = ("block not found", "header not found")


class RpcError(Exception):
    pass


class TryAgain(RpcError):
    pass


class Rejected(RpcError):
    """The node understood the call and refused it."""

    def __init__(self, error: dict):
        super().__init__(str(error.get("message"))[:300])
        self.code = error.get("code")


async def batch(url: str, calls: list[tuple[str, list]]) -> list:
    """Results in the order of the calls. Raises RpcError unless every call succeeds."""
    body = [
        {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
        for i, (method, params) in enumerate(calls)
    ]
    for wait in RETRY_WAITS:
        try:
            return await _send(url, body)
        except TryAgain:
            await asyncio.sleep(wait)
    return await _send(url, body)


async def _send(url: str, body: list[dict]) -> list:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(url, json=body)
        if response.status_code == 429 or "limit reached" in response.text:
            raise TryAgain("node is rate limiting")
        items = response.raise_for_status().json()
        for item in items:
            if isinstance(item.get("error"), dict):
                if str(item["error"].get("message")).lower().startswith(BEHIND):
                    raise TryAgain("node has not seen this block yet")
                raise Rejected(item["error"])
        results = {item["id"]: item["result"] for item in items}
        return [results[i] for i in range(len(body))]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        # Never the full error: it contains the URL, and with it the provider's API key
        status = getattr(getattr(e, "response", None), "status_code", "")
        raise RpcError(f"RPC call failed: {type(e).__name__} {status}".rstrip()) from None


def eth_call(to: str, data: str, block: int | str = "latest") -> tuple[str, list]:
    return "eth_call", [{"to": to, "data": data}, block if isinstance(block, str) else hex(block)]
