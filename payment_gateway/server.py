"""
X402-gated API server. Business endpoints that require micropayments.
Agents must pay USDC via X402 to access these endpoints.

X402 only: payments here are NOT checked by PayGuard. Use main.py for that.
"""

import os

from dotenv import load_dotenv
from fastapi import FastAPI
from x402 import (
    FacilitatorConfig,
    SettleResponse,
    SkipSettleResult,
    x402ResourceServer,
)
from x402.http import HTTPFacilitatorClient
from x402.http.middleware.fastapi import PaymentMiddlewareASGI
from x402.mechanisms.evm.exact import ExactEvmServerScheme

from api.paid import router as paid_router
from payment_gateway.guard import payment_id
from payment_gateway.testnet import TestnetFacilitatorClient

load_dotenv()

FACILITATOR_URL = os.getenv("FACILITATOR_URL", "https://x402.org/facilitator")
SERVER_ADDRESS = os.getenv("SERVER_EVM_ADDRESS")
NETWORK = os.getenv("NETWORK", "eip155:84532")  # Base Sepolia
TESTNET_MODE = os.getenv("TESTNET_MODE", "true").lower() == "true"


def create_x402_app() -> FastAPI:
    app = FastAPI(title="PayGuard - Protected API Services")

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

    app.include_router(paid_router)

    @app.get("/health")
    async def health():
        return {"status": "ok", "x402_enabled": True, "network": NETWORK}

    return app


if __name__ == "__main__":
    import uvicorn

    app = create_x402_app()
    uvicorn.run(app, host="0.0.0.0", port=8001)
