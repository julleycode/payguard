"""
PayGuard — AI-powered compliance layer for autonomous agent payments.
Unified server: X402-gated endpoints + PayGuard pipeline + dashboard API.
"""

import logging
import os
import random
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))

import uvicorn
from dotenv import load_dotenv
from eth_utils import is_address
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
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
from db.database import async_session, init_db
from payment_gateway.guard import PaymentGuard, payment_id

load_dotenv()

logger = logging.getLogger("payguard")

FACILITATOR_URL = os.getenv("FACILITATOR_URL", "https://x402.org/facilitator")
SERVER_ADDRESS = os.getenv("SERVER_EVM_ADDRESS")
NETWORK = os.getenv("NETWORK", "eip155:84532")
TESTNET_MODE = os.getenv("TESTNET_MODE", "true").lower() == "true"
CORS_ORIGINS = os.getenv("CORS_ORIGINS", "http://localhost:3001")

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

TESTNETS = ("eip155:84532", "eip155:11155111")


def check_config() -> None:
    """Refuse to start with settings that would lose money or expose data."""
    problems = []
    if not SERVER_ADDRESS or not is_address(SERVER_ADDRESS):
        problems.append("SERVER_EVM_ADDRESS must be a valid EVM address")
    if TESTNET_MODE and NETWORK not in TESTNETS:
        problems.append(
            f"TESTNET_MODE skips settlement, so it cannot run on {NETWORK}; set TESTNET_MODE=false"
        )
    if not TESTNET_MODE and not os.getenv("PAYGUARD_API_KEY"):
        problems.append("PAYGUARD_API_KEY is required when TESTNET_MODE=false")
    if problems:
        raise RuntimeError("Invalid configuration: " + "; ".join(problems))
    if not os.getenv("PAYGUARD_API_KEY"):
        logger.warning("PAYGUARD_API_KEY is not set: the dashboard API is open to anyone")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    check_config()
    await init_db()
    print(f"PayGuard started. X402={'testnet' if TESTNET_MODE else 'live'} | Network={NETWORK}")
    print(f"Server wallet: {SERVER_ADDRESS}")
    print(f"Paid endpoints: {list(ROUTE_CONFIG.keys())}")
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="PayGuard",
        description="AI-powered compliance layer for autonomous agent payments via X402",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request, exc):
        # The default handler echoes the input, which crashes on NaN and Infinity
        errors = [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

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
            return SkipSettleResult(
                result=SettleResponse(
                    success=True,
                    transaction=payment_id(context.payment_payload),
                    network=NETWORK,
                )
            )

    # --- PayGuard: approves or denies every verified payment before it settles ---
    PaymentGuard(orchestrator, NETWORK).register(resource_server)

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
        try:
            async with async_session() as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            logger.exception("Health check: database unavailable")
            return JSONResponse({"status": "database_unavailable"}, status_code=503)
        return {
            "status": "ok",
            "x402_enabled": True,
            "network": NETWORK,
            "testnet_mode": TESTNET_MODE,
        }

    # --- Middleware (last added = outermost) ---
    app.add_middleware(PaymentMiddlewareASGI, routes=ROUTE_CONFIG, server=resource_server)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in CORS_ORIGINS.split(",") if o.strip()],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    return app


app = create_app()

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=os.getenv("RELOAD", "false").lower() == "true",
    )
