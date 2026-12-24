"""Testnet mode: accept valid signatures from wallets that hold no USDC."""

from x402 import VerifyResponse
from x402.http import HTTPFacilitatorClient


class TestnetFacilitatorClient(HTTPFacilitatorClient):
    """Treats "insufficient balance" as verified.

    The facilitator checks the signature first and reports a bad one separately, so
    forged payments are still rejected. Only use this with settlement skipped.
    """

    __test__ = False  # not a pytest class, despite the name

    async def verify(self, *args, **kwargs) -> VerifyResponse:
        result = await super().verify(*args, **kwargs)
        if not result.is_valid and "insufficient_balance" in (result.invalid_reason or ""):
            return VerifyResponse(is_valid=True, payer=result.payer)
        return result
