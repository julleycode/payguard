"""
X402-gated API server. Mock business endpoints that require micropayments.
Agents must pay USDC via X402 to access these endpoints.
"""

import hashlib
import os
import random
from datetime import datetime, timezone

from dotenv import load_dotenv
from fastapi import FastAPI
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

load_dotenv()

FACILITATOR_URL = os.getenv("FACILITATOR_URL", "https://x402.org/facilitator")
SERVER_ADDRESS = os.getenv("SERVER_EVM_ADDRESS")
NETWORK = os.getenv("NETWORK", "eip155:84532")  # Base Sepolia
TESTNET_MODE = os.getenv("TESTNET_MODE", "true").lower() == "true"


def create_x402_app() -> FastAPI:
    app = FastAPI(title="PayGuard - Protected API Services")

    resource_server = x402ResourceServer(
        HTTPFacilitatorClient(FacilitatorConfig(url=FACILITATOR_URL))
    )
    resource_server.register(NETWORK, ExactEvmServerScheme())

    if TESTNET_MODE:
        # Recover from insufficient_balance errors on testnet by accepting
        # the cryptographically valid signature even when the wallet is unfunded.
        # The facilitator already verified the signature is valid (200 OK).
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
            # Generate a deterministic mock tx hash from the payment payload
            payload_bytes = str(getattr(context, "payload", "")).encode()
            mock_tx = "0x" + hashlib.sha256(payload_bytes).hexdigest()
            return SkipSettleResult(
                result=SettleResponse(
                    success=True,
                    transaction=mock_tx,
                    network=NETWORK,
                )
            )

    routes = {
        "GET /api/market-data": {
            "accepts": [
                {
                    "scheme": "exact",
                    "pay_to": SERVER_ADDRESS,
                    "price": "$0.001",
                    "network": NETWORK,
                }
            ],
            "extensions": {},
        },
        "GET /api/sentiment-analysis": {
            "accepts": [
                {
                    "scheme": "exact",
                    "pay_to": SERVER_ADDRESS,
                    "price": "$0.002",
                    "network": NETWORK,
                }
            ],
            "extensions": {},
        },
        "POST /api/generate-report": {
            "accepts": [
                {
                    "scheme": "exact",
                    "pay_to": SERVER_ADDRESS,
                    "price": "$0.005",
                    "network": NETWORK,
                }
            ],
            "extensions": {},
        },
    }

    app.add_middleware(PaymentMiddlewareASGI, routes=routes, server=resource_server)

    @app.get("/api/market-data")
    async def get_market_data():
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "btc_usd": 68000 + random.uniform(-500, 500),
            "eth_usd": 3800 + random.uniform(-50, 50),
            "sol_usd": 180 + random.uniform(-5, 5),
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

    @app.get("/health")
    async def health():
        return {"status": "ok", "x402_enabled": True, "network": NETWORK}

    return app


if __name__ == "__main__":
    import uvicorn

    app = create_x402_app()
    uvicorn.run(app, host="0.0.0.0", port=8001)
