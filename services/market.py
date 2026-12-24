"""
Data behind the paid endpoints. Both sources may be used in a paid service:

- Prices are read from the public Base blockchain: 5-minute averages of the Uniswap v3
  cbBTC/USDC and WETH/USDC pools. Exchange APIs such as Coinbase's forbid passing on their data
  or anything derived from it.
- Sentiment is alternative.me's Fear & Greed index, whose terms allow commercial use if the
  source is named next to the data. Keep the `source` fields.

If a source is down or returns nonsense, MarketDataError is raised and the endpoint answers
503. x402 does not settle on error responses, so agents never pay for missing data.
"""

import asyncio
import logging
import os
import time
from bisect import bisect
from datetime import datetime, timezone

import httpx
from dotenv import load_dotenv
from eth_abi import decode, encode

from services import rpc

load_dotenv()

logger = logging.getLogger("payguard.market")

BASE_RPC_URL = os.getenv("BASE_RPC_URL", "https://mainnet.base.org")
SENTIMENT_API_URL = os.getenv("SENTIMENT_API_URL", "https://api.alternative.me")

# asset: pool, and how to turn the pool's token1/token0 price into dollars
POOLS = {
    "btc": ("0xfbb6eed8e7aa03b138556eedaf5d271a5e1e43ef", lambda raw: 1e2 / raw),
    "eth": ("0xd0b53d9277642d899df5c87a3966a349a798f224", lambda raw: raw * 1e12),
}
PRICE_SOURCE = "Uniswap v3 on Base (cbBTC/USDC, WETH/USDC)"
AVERAGE_SECONDS = 300  # an average cannot be moved by a single large trade
# observe(uint32[]): the pool's own price history
OBSERVE = "0x883bdbfd" + encode(["uint32[]"], [[AVERAGE_SECONDS, 0]]).hex()

HOUR, DAY = 3600, 86400
SPEED_SAMPLE = 10_000  # blocks
TIME_TOLERANCE = 60  # seconds
MAX_BLOCK_AGE = 120
# The public node allows 25 calls a second; the first report needs about 100
HISTORY_CHUNK = 8
HISTORY_PAUSE = 1.1
PRICE_TTL = 10
SENTIMENT_TTL = 600  # the index changes once a day
TIMEOUT = 5


class MarketDataError(Exception):
    pass


def _price(asset: str, result: str) -> float:
    ticks, _ = decode(["int56[]", "uint160[]"], bytes.fromhex(result.removeprefix("0x")))
    price = POOLS[asset][1](1.0001 ** ((ticks[1] - ticks[0]) / AVERAGE_SECONDS))
    if not 1 < price < 1e8:
        raise ValueError(f"implausible {asset} price: {price}")
    return price


async def _timestamps(blocks: list[int]) -> list[int]:
    await asyncio.sleep(HISTORY_PAUSE)
    calls = [("eth_getBlockByNumber", [hex(b), False]) for b in blocks]
    return [int(b["timestamp"], 16) for b in await rpc.batch(BASE_RPC_URL, calls)]


class MarketData:
    def __init__(self):
        self._cache: dict[str, tuple[float, dict]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._history: dict[int, dict] = {}  # by time; the past never changes

    async def _cached(self, key: str, ttl: float, fetch) -> dict:
        """Fetch at most once per ttl, however many agents ask at the same time."""
        async with self._locks.setdefault(key, asyncio.Lock()):
            stored = self._cache.get(key)
            if stored and time.monotonic() - stored[0] < ttl:
                return stored[1]
            try:
                value = await fetch()
            except Exception as e:  # a source can break in any way; never charge for it
                logger.warning("Market data source %s failed: %r", key, e)
                raise MarketDataError(f"{key} source unavailable") from e
            self._cache[key] = (time.monotonic(), value)
            return value

    @staticmethod
    async def _prices_at(blocks: list) -> list[dict]:
        calls = [rpc.eth_call(pool, OBSERVE, b) for b in blocks for pool, _ in POOLS.values()]
        results = iter(await rpc.batch(BASE_RPC_URL, calls))
        return [{asset: _price(asset, next(results)) for asset in POOLS} for _ in blocks]

    @staticmethod
    async def _blocks_at(times: list[int], known: dict[int, int]) -> list[int]:
        """Find the block at each time by its timestamp. Block speed is measured, never
        assumed, because Base has changed it. `known` maps timestamps to blocks."""

        def guess(t: int) -> int:
            stamps = sorted(known)
            i = min(max(bisect(stamps, t), 1), len(stamps) - 1)
            t0, t1 = stamps[i - 1], stamps[i]
            return max(1, round(known[t0] + (t - t0) * (known[t1] - known[t0]) / (t1 - t0)))

        for _ in range(10):
            blocks = [guess(t) for t in times]
            found = await _timestamps(blocks)
            if all(abs(f - t) <= TIME_TOLERANCE for f, t in zip(found, times, strict=True)):
                return blocks
            known.update(zip(found, blocks, strict=True))
        raise ValueError("could not find past blocks by time")

    async def _latest(self) -> dict:
        async def fetch():
            [block] = await rpc.batch(BASE_RPC_URL, [("eth_getBlockByNumber", ["latest", False])])
            number, timestamp = int(block["number"], 16), int(block["timestamp"], 16)
            if time.time() - timestamp > MAX_BLOCK_AGE:
                raise ValueError("node is behind the chain")
            [prices] = await self._prices_at([number])
            as_of = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
            return {"block": number, "time": timestamp, "as_of": as_of, "prices": prices}

        return await self._cached("price", PRICE_TTL, fetch)

    async def prices(self) -> dict:
        latest = await self._latest()
        return {
            "timestamp": latest["as_of"],
            **{f"{asset}_usd": round(p, 2) for asset, p in latest["prices"].items()},
            "source": PRICE_SOURCE,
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
                "source_url": "https://alternative.me/crypto/fear-and-greed-index/",
            }

        return await self._cached("sentiment", SENTIMENT_TTL, fetch)

    async def report(self) -> dict:
        """24-hour summary from hourly prices. Descriptive only, no advice."""
        latest = await self._latest()

        async def fetch():
            now = latest["time"]
            # 24 hours ago to within 5 minutes, then every full hour since
            opening = (now - DAY) // 300 * 300
            hours = range(opening // HOUR * HOUR + HOUR, now, HOUR)
            times = [opening, *hours]
            missing = [t for t in times if t not in self._history]
            known = {now: latest["block"]}
            if missing:
                earlier = latest["block"] - SPEED_SAMPLE
                known[(await _timestamps([earlier]))[0]] = earlier
            for i in range(0, len(missing), HISTORY_CHUNK):
                chunk = missing[i : i + HISTORY_CHUNK]
                blocks = await self._blocks_at(chunk, known)
                self._history.update(zip(chunk, await self._prices_at(blocks), strict=True))
            self._history = {t: self._history[t] for t in times}
            return self._summary(latest, list(self._history.values()))

        return await self._cached("report", PRICE_TTL, fetch)

    @staticmethod
    def _summary(latest: dict, history: list[dict]) -> dict:
        assets, parts = {}, []
        for asset, last in latest["prices"].items():
            series = [h[asset] for h in history] + [last]
            change = (last / series[0] - 1) * 100
            assets[asset] = {
                "last_usd": round(last, 2),
                "change_24h_pct": round(change, 2),
                "range_24h_pct": round((max(series) / min(series) - 1) * 100, 2),
            }
            parts.append(f"{asset.upper()} {change:+.2f}%")
        widest = max(a["range_24h_pct"] for a in assets.values())
        level = "low" if widest < 3 else "medium" if widest < 8 else "high"
        return {
            "report_id": f"RPT-{latest['block']}",
            "timestamp": latest["as_of"],
            "summary": f"Last 24h: {', '.join(parts)}. Widest price range {widest:.2f}%, "
            "from hourly prices.",
            "risk_level": level,
            "assets": assets,
            "source": PRICE_SOURCE,
        }


market = MarketData()
