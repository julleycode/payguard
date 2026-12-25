"""
Client side of managed wallets, for agents that must not hold a private key.

    wallet = ManagedWallet("https://payguard.example", token)
    await wallet.call_api("https://some-api.example/data")       # pays x402 if asked to
    await wallet.transfer("0x...", "1.50", request_id="invoice-7")
    await wallet.transaction("0x...", data="0x...")              # swap or other contract

A denial raises PaymentDenied. Systems with their own keys can use `authorized()` instead.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict, is_dataclass

import httpx

from payment_gateway.client import AgentWallet

logger = logging.getLogger("payguard.client")


class PaymentDenied(Exception):
    pass


class ApprovalRequired(PaymentDenied):
    """A person has to approve first. Repeat the same call afterwards."""


def _checked(response: httpx.Response) -> dict:
    if response.is_success:
        return response.json()
    try:
        body = response.json()
        reason = body.get("reason") or body.get("detail")
        if body.get("error") == "approval_required":
            raise ApprovalRequired(f"{reason} ({body['approval_id']})")
    except ValueError:
        reason = response.text[:200]
    raise PaymentDenied(f"{response.status_code}: {reason}")


class RemoteSigner:
    """Signer for the x402 SDK that asks PayGuard for each signature."""

    def __init__(self, base_url: str, token: str):
        self._http = httpx.Client(
            base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=60
        )
        self.address = _checked(self._http.get("/wallet"))["address"]

    def sign_typed_data(self, domain, types, primary_type, message) -> bytes:
        def plain(value):
            return "0x" + value.hex() if isinstance(value, bytes) else str(value)

        if is_dataclass(domain):
            d = asdict(domain)
            domain = {"chainId": d["chain_id"], "verifyingContract": d["verifying_contract"]}
        body = {
            "domain": {k: plain(v) for k, v in domain.items()},
            "primary_type": primary_type,
            "message": {k: plain(v) for k, v in message.items()},
        }
        signature = _checked(self._http.post("/wallet/sign", json=body))["signature"]
        return bytes.fromhex(signature.removeprefix("0x"))


class ManagedWallet(AgentWallet):
    def __init__(self, base_url: str, token: str, name: str = "agent"):
        super().__init__(name=name, signer=RemoteSigner(base_url, token))
        # The SDK stops at $1 per payment by default. Here the wallet's own limits decide.
        self._client.set_spend_controls({"max_amount_per_payment": False})
        self._base_url = base_url
        self._headers = {"Authorization": f"Bearer {token}"}

    async def _post(self, path: str, body: dict) -> dict:
        async with httpx.AsyncClient(
            base_url=self._base_url, headers=self._headers, timeout=120
        ) as http:
            return _checked(await http.post(path, json=body))

    async def info(self) -> dict:
        async with httpx.AsyncClient(
            base_url=self._base_url, headers=self._headers, timeout=30
        ) as http:
            return _checked(await http.get("/wallet"))

    async def transfer(self, to: str, amount_usdc: str, request_id: str | None = None) -> dict:
        """Repeat a call with the same request_id after a timeout: it is never paid twice."""
        return await self._post(
            "/wallet/transfer",
            {"to": to, "amount_usdc": str(amount_usdc), "request_id": request_id},
        )

    async def transaction(
        self, to: str, data: str = "0x", value_wei: int = 0, request_id: str | None = None
    ) -> dict:
        return await self._post(
            "/wallet/transaction",
            {"to": to, "data": data, "value_wei": value_wei, "request_id": request_id},
        )


class Approval:
    tx_hash: str | None = None  # set this to link the payment to its transaction


@asynccontextmanager
async def authorized(
    base_url: str, api_key: str, sender: str, receiver: str, amount_usd: float, endpoint: str
):
    """Ask PayGuard before paying with your own key:

        async with authorized(url, key, me, them, 1.5, "invoice 7") as approval:
            approval.tx_hash = await pay(...)

    Raises PaymentDenied if refused or unreachable, so the body never runs without approval.
    If the body raises, the amount is released.
    """
    async with httpx.AsyncClient(
        base_url=base_url, headers={"X-API-Key": api_key}, timeout=60
    ) as http:
        request = {
            "sender": sender,
            "receiver": receiver,
            "amount_usd": float(amount_usd),
            "endpoint": endpoint,
        }
        try:
            answer = _checked(await http.post("/dashboard/authorize", json=request))
        except httpx.HTTPError as e:
            raise PaymentDenied(f"PayGuard is unreachable: {e!r}") from e
        if not answer["approved"]:
            raise PaymentDenied(answer["reason"])
        approval, success = Approval(), False
        try:
            yield approval
            success = True
        finally:
            report = {"success": success, "tx_hash": approval.tx_hash if success else None}
            await _report(http, answer["id"], report)


async def _report(http: httpx.AsyncClient, approval_id: str, report: dict) -> None:
    """Never raises: the money may have moved, and an error would look like a failed payment
    and invite a second one. Unreported amounts stay reserved, which is the safe side."""
    for wait in (0, 1, 3):
        await asyncio.sleep(wait)
        try:
            response = await http.post(f"/dashboard/authorize/{approval_id}/complete", json=report)
            if response.is_success or response.status_code == 404:
                return
        except httpx.HTTPError:
            pass
    logger.error("Could not report %s to PayGuard; its amount stays reserved", approval_id)
