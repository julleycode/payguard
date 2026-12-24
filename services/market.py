"""
Data behind the paid endpoints.

Prices: Coinbase Exchange public API. Sentiment: alternative.me Fear & Greed index.
If a source is down or returns nonsense, MarketDataError is raised and the endpoint answers
503. x402 does not settle on error responses, so agents never pay for missing data.
"""

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timezone

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("payguard.market")

PRICE_API_URL = os.getenv("PRICE_API_URL", "https://api.exchange.coinbase.com")
SENTIMENT_API_URL = os.getenv("SENTIMENT_API_URL", "https://api.alternative.me")
ASSETS = {"btc": "BTC-USD", "eth": "ETH-USD", "sol": "SOL-USD"}
PRICE_TTL = 10
SENTIMENT_TTL = 600  # the index changes once a day
TIMEOUT = 5


class MarketDataError(Exception):
    pass


def _positive(value) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"not a positive number: {value!r}")
    return number


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MarketData:
    def __init__(self):
        self._cache: dict[str, tuple[float, dict]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _cached(self, key: str, ttl: float, fetch) -> dict:
        """Fetch at most once per ttl, however many agents ask at the same time."""
        async with self._locks.setdefault(key, asyncio.Lock()):
            stored = self._cache.get(key)
            if stored and time.monotonic() - stored[0] < ttl:
                return stored[1]
            try:
                value = await fetch()
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
                logger.warning("Market data source %s failed: %r", key, e)
                raise MarketDataError(f"{key} source unavailable") from e
            self._cache[key] = (time.monotonic(), value)
            return value

    async def _stats(self) -> dict:
        async def fetch():
            async with httpx.AsyncClient(timeout=TIMEOUT, base_url=PRICE_API_URL) as client:
                replies = await asyncio.gather(
                    *[client.get(f"/products/{product}/stats") for product in ASSETS.values()]
                )
            stats = {"as_of": _now()}
            for asset, reply in zip(ASSETS, replies, strict=True):
                body = reply.raise_for_status().json()
                stats[asset] = {k: _positive(body[k]) for k in ("open", "high", "low", "last")}
            return stats

        return await self._cached("price", PRICE_TTL, fetch)

    async def prices(self) -> dict:
        stats = await self._stats()
        return {
            "timestamp": stats["as_of"],
            **{f"{asset}_usd": stats[asset]["last"] for asset in ASSETS},
            "source": "Coinbase Exchange",
        }

    async def sentiment(self) -> dict:
        async def fetch():
            async with httpx.AsyncClient(timeout=TIMEOUT, base_url=SENTIMENT_API_URL) as client:
                reply = await client.get("/fng/", params={"limit": 1})
            entry = reply.raise_for_status().json()["data"][0]
            index = int(entry["value"])
            if not 0 <= index <= 100:
                raise ValueError(f"index out of range: {index}")
            return {
                "timestamp": datetime.fromtimestamp(
                    int(entry["timestamp"]), timezone.utc
                ).isoformat(),
                "overall": "bearish" if index < 45 else "bullish" if index > 55 else "neutral",
                "fear_greed_index": index,
                "classification": str(entry["value_classification"]),
                "source": "alternative.me Crypto Fear & Greed Index",
            }

        return await self._cached("sentiment", SENTIMENT_TTL, fetch)

    async def report(self) -> dict:
        """24-hour summary computed from exchange data. Descriptive only, no advice."""
        stats = await self._stats()
        assets, parts = {}, []
        for asset in ASSETS:
            s = stats[asset]
            change = (s["last"] / s["open"] - 1) * 100
            swing = (s["high"] / s["low"] - 1) * 100
            assets[asset] = {
                "last_usd": s["last"],
                "change_24h_pct": round(change, 2),
                "range_24h_pct": round(swing, 2),
            }
            parts.append(f"{asset.upper()} {change:+.2f}%")
        widest = max(a["range_24h_pct"] for a in assets.values())
        level = "low" if widest < 3 else "medium" if widest < 8 else "high"
        return {
            "report_id": f"RPT-{int(datetime.fromisoformat(stats['as_of']).timestamp())}",
            "timestamp": stats["as_of"],
            "summary": f"Last 24h: {', '.join(parts)}. Widest price range {widest:.2f}%.",
            "risk_level": level,
            "assets": assets,
            "source": "Coinbase Exchange",
        }


market = MarketData()
