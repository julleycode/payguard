"""
X402 client — an agent wallet that pays for API calls automatically.
Uses the real x402 SDK for on-chain payments via Base Sepolia.
"""

import asyncio
import os
from datetime import datetime, timezone

from dotenv import load_dotenv
from eth_account import Account
from x402 import x402Client
from x402.http import x402HTTPClient
from x402.http.clients import x402HttpxClient
from x402.mechanisms.evm import EthAccountSigner
from x402.mechanisms.evm.exact.register import register_exact_evm_client

load_dotenv()


class AgentWallet:
    """An AI agent's wallet that makes X402 payments on Base Sepolia."""

    def __init__(self, private_key: str | None = None, name: str = "agent", signer=None):
        """Without a `signer`, pays with the private key given or in AGENT_EVM_PRIVATE_KEY."""
        self.name = name
        if signer is None:
            key = private_key or os.getenv("AGENT_EVM_PRIVATE_KEY")
            signer = EthAccountSigner(Account.from_key(key))

        self._client = x402Client()
        register_exact_evm_client(self._client, signer)

        self._http_helper = x402HTTPClient(self._client)
        self.address = signer.address
        self.tx_log: list[dict] = []

    async def call_api(self, url: str, method: str = "GET", **kwargs) -> dict:
        """Make a paid API call. X402 SDK handles 402 -> payment -> retry."""
        # Settling takes a few seconds; giving up earlier means paying for no answer
        async with x402HttpxClient(self._client, timeout=60) as http:
            if method.upper() == "GET":
                response = await http.get(url, **kwargs)
            elif method.upper() == "POST":
                response = await http.post(url, **kwargs)
            else:
                raise ValueError(f"Unsupported method: {method}")

            await response.aread()

            tx_record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "agent": self.name,
                "address": self.address,
                "url": url,
                "method": method,
                "status_code": response.status_code,
                "settled": False,
                "tx_hash": None,
            }

            if response.is_success:
                try:
                    settle = self._http_helper.get_payment_settle_response(
                        lambda name: response.headers.get(name)
                    )
                    tx_record["settled"] = settle.success
                    tx_record["tx_hash"] = getattr(settle, "transaction", None)
                except Exception:
                    # No settlement header: a free endpoint, nothing was paid
                    pass

            self.tx_log.append(tx_record)

            return {
                "status_code": response.status_code,
                "data": response.json() if response.is_success else None,
                "error": response.text if not response.is_success else None,
                "payment": tx_record,
            }


async def e2e_test():
    """End-to-end: agent wallet pays for API calls on X402 server."""
    server_url = os.getenv("RESOURCE_SERVER_URL", "http://localhost:8001")

    agent = AgentWallet(name="data-fetcher")
    print(f"Agent: {agent.name}")
    print(f"Wallet: {agent.address}")
    print(f"Server: {server_url}")
    print()

    # Test 1: Free health check
    print("=== Test 1: Health (free) ===")
    import httpx

    async with httpx.AsyncClient() as raw:
        r = await raw.get(f"{server_url}/health")
        print(f"  Status: {r.status_code}")
        print(f"  Data: {r.json()}")

    # Test 2: Paid endpoint without payment (expect 402)
    print("\n=== Test 2: Market Data without payment (expect 402) ===")
    async with httpx.AsyncClient() as raw:
        r = await raw.get(f"{server_url}/api/market-data")
        print(f"  Status: {r.status_code}")
        if r.status_code == 402:
            print(f"  402 headers present: {'x-payment' in str(r.headers).lower()}")
            print("  Correct! Server requires payment.")

    # Test 3: Paid endpoint with X402 agent wallet
    print("\n=== Test 3: Market Data with X402 payment ===")
    result = await agent.call_api(f"{server_url}/api/market-data")
    print(f"  Status: {result['status_code']}")
    if result["data"]:
        print(f"  Data: {result['data']}")
    if result["payment"]["settled"]:
        print("  Payment settled: True")
        print(f"  TX hash: {result['payment']['tx_hash']}")
    if result.get("error"):
        print(f"  Error: {result['error'][:200]}")

    # Test 4: Second paid endpoint
    print("\n=== Test 4: Sentiment Analysis with X402 payment ===")
    result = await agent.call_api(f"{server_url}/api/sentiment-analysis")
    print(f"  Status: {result['status_code']}")
    if result["data"]:
        print(f"  Data: {result['data']}")
    if result.get("error"):
        print(f"  Error: {result['error'][:200]}")

    print(f"\nTotal X402 calls: {len(agent.tx_log)}")
    print(f"Settled: {sum(1 for t in agent.tx_log if t['settled'])}")


if __name__ == "__main__":
    asyncio.run(e2e_test())
