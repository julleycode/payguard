"""
PayGuard — AI-powered compliance layer for autonomous agent payments.
Unified server: X402-gated endpoints + PayGuard pipeline + dashboard API.
"""

import asyncio
import hmac
import logging
import os
import sys
from contextlib import asynccontextmanager

sys.path.insert(0, os.path.dirname(__file__))

import uvicorn
from dotenv import load_dotenv
from eth_utils import is_address
from fastapi import FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from x402 import (
    FacilitatorConfig,
    SettleResponse,
    SkipSettleResult,
    x402ResourceServer,
)
from x402.http import HTTPFacilitatorClient
from x402.http.middleware.fastapi import PaymentMiddlewareASGI
from x402.mechanisms.evm.exact import ExactEvmServerScheme

from api.events import listening
from api.paid import router as paid_router
from api.rate_limit import RateLimitMiddleware
from api.routes import orchestrator
from api.routes import router as dashboard_router
from api.wallets import add_error_handlers
from api.wallets import admin as wallet_admin_router
from api.wallets import agent as wallet_router
from db.database import IS_POSTGRES, SERVERLESS, async_session, init_db
from db.locks import single_server
from payment_gateway.guard import PaymentGuard, payment_id
from payment_gateway.reconcile import payment_rpc_url, reconciling
from payment_gateway.testnet import TestnetFacilitatorClient
from services.market import market
from wallet.chain import USDC
from wallet.keys import master_key
from wallet.service import WalletService
from wallet.watch import run_scheduled, watching

load_dotenv()

logger = logging.getLogger("payguard")

FACILITATOR_URL = os.getenv("FACILITATOR_URL", "https://x402.org/facilitator")
SERVER_ADDRESS = os.getenv("SERVER_EVM_ADDRESS")
NETWORK = os.getenv("NETWORK", "eip155:84532")
TESTNET_MODE = os.getenv("TESTNET_MODE", "true").lower() == "true"
RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", "300"))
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
    try:
        wallets_on = master_key() is not None
    except ValueError:
        wallets_on = False
        problems.append("WALLET_MASTER_KEY is invalid; see .env.example for how to create one")
    if wallets_on and not os.getenv("PAYGUARD_API_KEY"):
        problems.append("PAYGUARD_API_KEY is required when WALLET_MASTER_KEY is set")
    if wallets_on and NETWORK not in USDC:
        problems.append(f"Managed wallets work on {', '.join(USDC)}, not on {NETWORK}")
    if SERVERLESS and not IS_POSTGRES:
        problems.append("On Vercel, connect a PostgreSQL database; a local file would be lost")
    if SERVERLESS and len(os.getenv("CRON_SECRET", "")) < 16:
        problems.append("CRON_SECRET must have at least 16 characters on Vercel")
    if problems:
        raise RuntimeError("Invalid configuration: " + "; ".join(problems))
    if not os.getenv("PAYGUARD_API_KEY"):
        logger.warning("PAYGUARD_API_KEY is not set: the dashboard API is open to anyone")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    check_config()
    async with single_server(), listening():
        await init_db()
        rpc_url = payment_rpc_url(NETWORK)
        async with reconciling(NETWORK), watching(NETWORK, rpc_url):
            mode = "testnet" if TESTNET_MODE else "live"
            print(f"PayGuard started. X402={mode} | Network={NETWORK}")
            print(f"Server wallet: {SERVER_ADDRESS}")
            print(f"Paid endpoints: {list(ROUTE_CONFIG.keys())}")
            # The first report loads 24 hours of prices, which takes some seconds
            warm_up = asyncio.create_task(market.report())
            warm_up.add_done_callback(lambda t: t.cancelled() or t.exception())
            yield
            warm_up.cancel()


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

    facilitator = TestnetFacilitatorClient if TESTNET_MODE else HTTPFacilitatorClient
    resource_server = x402ResourceServer(facilitator(FacilitatorConfig(url=FACILITATOR_URL)))
    resource_server.register(NETWORK, ExactEvmServerScheme())

    if TESTNET_MODE:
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

    # --- Dashboard + health ---
    app.include_router(paid_router)
    app.include_router(dashboard_router)
    app.include_router(wallet_admin_router)
    app.include_router(wallet_router)
    add_error_handlers(app)
    if os.getenv("WALLET_MASTER_KEY") and NETWORK in USDC:
        app.state.wallets = WalletService(orchestrator, NETWORK, payment_rpc_url(NETWORK))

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

    @app.get("/cron")
    async def cron(authorization: str = Header("")):
        """Called every minute by Vercel's schedule, which sends CRON_SECRET."""
        secret = os.getenv("CRON_SECRET", "")
        given = authorization.removeprefix("Bearer ")
        if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
            raise HTTPException(401, "Invalid or missing CRON_SECRET")
        return await run_scheduled(payment_rpc_url(NETWORK), NETWORK)

    # --- Middleware (last added = outermost) ---
    app.add_middleware(PaymentMiddlewareASGI, routes=ROUTE_CONFIG, server=resource_server)
    app.add_middleware(RateLimitMiddleware, per_minute=RATE_LIMIT_PER_MINUTE)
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
