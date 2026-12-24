"""Canned replies in the format of the Coinbase and alternative.me APIs."""

import httpx

DEFAULTS = {
    "BTC-USD": {"open": "100000", "high": "104000", "low": "99000", "last": "102000"},
    "ETH-USD": {"open": "4000", "high": "4040", "low": "3960", "last": "3980"},
    "SOL-USD": {"open": "200", "high": "202", "low": "198", "last": "200"},
    "fng": {
        "data": [{"value": "30", "value_classification": "Fear", "timestamp": "1766534400"}]
    },
}


def handler(request: httpx.Request, replies: dict) -> httpx.Response:
    key = next(k for k in DEFAULTS if k in str(request.url))
    replies["calls"] = replies.get("calls", 0) + 1
    status, body = replies.get(key, (200, DEFAULTS[key]))
    if isinstance(body, str):
        return httpx.Response(status, text=body)
    return httpx.Response(status, json=body)
