"""Canned replies in the format of a Base node and the alternative.me API."""

import json
import math
import time

import httpx
from eth_abi import encode

BLOCK = 50_000_000
POOLS = {
    "0xfbb6eed8e7aa03b138556eedaf5d271a5e1e43ef": "btc",
    "0xd0b53d9277642d899df5c87a3966a349a798f224": "eth",
}
SENTIMENT = {
    "data": [{"value": "30", "value_classification": "Fear", "timestamp": "1766534400"}]
}


def observation(asset: str, usd: float) -> str:
    raw = 100 / usd if asset == "btc" else usd / 1e12
    tick = math.log(raw) / math.log(1.0001)
    data = encode(["int56[]", "uint160[]"], [[0, round(tick * 300)], [0, 0]])
    return "0x" + data.hex()


def handler(request: httpx.Request, replies: dict) -> httpx.Response:
    """`replies` may set: fng / rpc = (status, body), age, prices(asset, block), pool."""
    replies["calls"] = replies.get("calls", 0) + 1
    if "/fng/" in str(request.url):
        status, body = replies.get("fng", (200, SENTIMENT))
        return httpx.Response(status, json=body)
    if replies.get("limited", 0) > 0:
        replies["limited"] -= 1
        return httpx.Response(429)
    if replies.get("behind", 0) > 0 and b"eth_call" in request.content:
        replies["behind"] -= 1
        error = {"code": -32000, "message": "block not found: 0x4773c5e"}
        return httpx.Response(200, json=[{"jsonrpc": "2.0", "id": 0, "error": error}])
    if "rpc" in replies:
        status, body = replies["rpc"]
        return httpx.Response(status, text=body if isinstance(body, str) else json.dumps(body))

    price = replies.get("prices", lambda asset, _block: {"btc": 100_000, "eth": 4_000}[asset])
    results = []
    for call in json.loads(request.content):
        if call["method"] == "eth_getBlockByNumber":
            wanted = call["params"][0]
            block = BLOCK if wanted == "latest" else int(wanted, 16)
            ago = replies.get("seconds_ago", lambda b: (BLOCK - b) * 0.2)(block)
            stamp = int(time.time() - ago) - replies.get("age", 0)
            result = {"number": hex(block), "timestamp": hex(stamp)}
        else:
            target, block = call["params"]
            asset = POOLS[target["to"]]
            result = replies.get("pool") or observation(asset, price(asset, int(block, 16)))
        results.append({"jsonrpc": "2.0", "id": call["id"], "result": result})
    return httpx.Response(200, json=results[::-1])  # nodes may answer out of order
