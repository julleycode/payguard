"""
PayGuard — AI-powered compliance layer for autonomous agent payments.
Unified server: X402-gated endpoints + PayGuard pipeline + dashboard API.
"""

import asyncio
import hashlib
import os
import random
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from x402 import (
    FacilitatorConfig,
    RecoveredVerifyResult,
    SettleResponse,
    SkipSettleResult,
    VerifyResponse,
    x402ResourceServer,
)
from x402.http import HTTPFacilitatorClient
from x402.http.middleware.fastapi import PaymentMiddlewareASGI
from x402.mechanisms.evm.exact import ExactEvmServerScheme

from api.routes import orchestrator
from api.routes import router as dashboard_router
from db.database import init_db
from payment_gateway.monitor import extract_payer_from_payload, log_transaction

load_dotenv()

FACILITATOR_URL = os.getenv("FACILITATOR_URL", "https://x402.org/facilitator")
SERVER_ADDRESS = os.getenv("SERVER_EVM_ADDRESS")
NETWORK = os.getenv("NETWORK", "eip155:84532")
TESTNET_MODE = os.getenv("TESTNET_MODE", "true").lower() == "true"

ROUTE_CONFIG = {
    "GET /api/market-data": {
        "accepts": [{"scheme": "exact", "pay_to": SERVER_ADDRESS, "price": "$0.001", "network": NETWORK}],
        "extensions": {},
    },
    "GET /api/sentiment-analysis": {
        "accepts": [{"scheme": "exact", "pay_to": SERVER_ADDRESS, "price": "$0.002", "network": NETWORK}],
        "extensions": {},
    },
    "POST /api/generate-report": {
        "accepts": [{"scheme": "exact", "pay_to": SERVER_ADDRESS, "price": "$0.005", "network": NETWORK}],
        "extensions": {},
    },
}

ROUTE_PRICES = {}
for _rk, _rc in ROUTE_CONFIG.items():
    ROUTE_PRICES[_rk] = float(_rc["accepts"][0]["price"].replace("$", ""))

# Pending settlements queue — on_after_settle is sync, so we enqueue for async processing
_settle_queue: asyncio.Queue = asyncio.Queue()


async def _process_settlements():
    """Background task: pull settle events, evaluate THEN log with results."""
    while True:
        tx_data = await _settle_queue.get()
        try:
            evaluation = await orchestrator.evaluate_transaction(tx_data)

            tx_data["policy_decision"] = evaluation["policy"]["decision"]
            tx_data["anomaly_score"] = evaluation["anomaly"]["score"]
            tx_data["flagged"] = 1 if evaluation["final_decision"] in ("block", "review") else 0

            await log_transaction(tx_data)
        except Exception as e:
            print(f"[PayGuard] Settlement processing error: {e}")


def create_app() -> FastAPI:
    app = FastAPI(
        title="PayGuard",
        description="AI-powered compliance layer for autonomous agent payments via X402",
        version="0.1.0",
    )

    resource_server = x402ResourceServer(
        HTTPFacilitatorClient(FacilitatorConfig(url=FACILITATOR_URL))
    )
    resource_server.register(NETWORK, ExactEvmServerScheme())

    if TESTNET_MODE:
        @resource_server.on_verify_failure
        def _recover_verify(context):
            err = str(getattr(context, "error", ""))
            if "insufficient_balance" in err:
                return RecoveredVerifyResult(
                    result=VerifyResponse(
                        is_valid=True,
                        payer=getattr(context, "payer", None)
                        or getattr(getattr(context, "payload", None), "payer", None),
                    )
                )
            return None

        @resource_server.on_before_settle
        def _skip_settle(context):
            payload_bytes = str(getattr(context, "payload", "")).encode()
            mock_tx = "0x" + hashlib.sha256(payload_bytes).hexdigest()
            return SkipSettleResult(
                result=SettleResponse(success=True, transaction=mock_tx, network=NETWORK)
            )

    # --- PayGuard monitor hook: fires after every successful settlement ---
    @resource_server.on_after_settle
    def _on_settled(context):
        payment_payload = getattr(context, "payment_payload", None)
        settle_result = getattr(context, "result", None)
        requirements = getattr(context, "requirements", None)

        payer = extract_payer_from_payload(payment_payload) if payment_payload else "unknown"
        tx_hash = getattr(settle_result, "transaction", None) if settle_result else None
        pay_to = getattr(requirements, "pay_to", SERVER_ADDRESS) if requirements else SERVER_ADDRESS

        transport = getattr(context, "transport_context", None)
        method = "GET"
        path = "/unknown"
        if transport:
            req = getattr(transport, "request", None)
            if req:
                method = getattr(req, "method", "GET")
                path = getattr(req, "path", "/unknown")

        route_key = f"{method} {path}"
        amount = ROUTE_PRICES.get(route_key, 0.01)

        tx_data = {
            "timestamp": datetime.now(timezone.utc),
            "sender": payer,
            "receiver": pay_to,
            "amount_usd": amount,
            "endpoint": route_key,
            "method": method,
            "status": "settled",
            "tx_hash": tx_hash,
            "network": NETWORK,
        }

        try:
            _settle_queue.put_nowait(tx_data)
        except Exception:
            pass

    # --- X402-gated business endpoints ---

    @app.get("/api/market-data")
    async def get_market_data():
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "btc_usd": round(68000 + random.uniform(-500, 500), 2),
            "eth_usd": round(3800 + random.uniform(-50, 50), 2),
            "sol_usd": round(180 + random.uniform(-5, 5), 2),
            "source": "payguard-market-feed",
        }

    @app.get("/api/sentiment-analysis")
    async def get_sentiment():
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "overall": random.choice(["bullish", "bearish", "neutral"]),
            "confidence": round(random.uniform(0.6, 0.95), 2),
            "signals": {
                "social": random.choice(["positive", "negative", "mixed"]),
                "volume": random.choice(["high", "normal", "low"]),
                "whale_activity": random.choice(["detected", "none"]),
            },
        }

    @app.post("/api/generate-report")
    async def generate_report():
        return {
            "report_id": f"RPT-{random.randint(10000, 99999)}",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "summary": "Market conditions stable. Recommend hold positions.",
            "risk_level": random.choice(["low", "medium", "high"]),
        }

    # --- Dashboard + health ---
    app.include_router(dashboard_router)

    @app.get("/")
    async def root():
        return {
            "name": "PayGuard",
            "version": "0.1.0",
            "x402_enabled": True,
            "network": NETWORK,
            "testnet_mode": TESTNET_MODE,
            "endpoints": {
                "paid": list(ROUTE_CONFIG.keys()),
                "dashboard": "/dashboard",
                "stream": "/dashboard/stream",
                "health": "/health",
            },
        }

    @app.get("/health")
    async def health():
        return {"status": "ok", "x402_enabled": True, "network": NETWORK, "testnet_mode": TESTNET_MODE}

    # --- Middleware (last added = outermost) ---
    app.add_middleware(PaymentMiddlewareASGI, routes=ROUTE_CONFIG, server=resource_server)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.on_event("startup")
    async def startup():
        await init_db()
        asyncio.create_task(_process_settlements())
        print(f"PayGuard started. X402={'testnet' if TESTNET_MODE else 'live'} | Network={NETWORK}")
        print(f"Server wallet: {SERVER_ADDRESS}")
        print(f"Paid endpoints: {list(ROUTE_CONFIG.keys())}")

    return app


app = create_app()

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
