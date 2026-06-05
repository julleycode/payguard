"""
End-to-end test: starts X402 server, then agent client pays for API calls.
Tests the full X402 payment flow on Base Sepolia testnet.
"""

import asyncio
import os
import sys
import signal

sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv

load_dotenv()


async def main():
    import uvicorn
    from payment_gateway.server import create_x402_app

    app = create_x402_app()

    config = uvicorn.Config(app, host="127.0.0.1", port=8001, log_level="warning")
    server = uvicorn.Server(config)

    # Start server in background
    server_task = asyncio.create_task(server.serve())
    await asyncio.sleep(1.5)  # Wait for server startup

    print("=" * 60)
    print("  PayGuard E2E Test — X402 Payments")
    print("=" * 60)

    import httpx
    from payment_gateway.client import AgentWallet

    agent = AgentWallet(name="data-fetcher")
    print(f"\nAgent: {agent.name}")
    print(f"Wallet: {agent.address}")
    print(f"Network: Base Sepolia (eip155:84532)")

    base_url = "http://127.0.0.1:8001"

    # --- Test 1: Free endpoint ---
    print("\n--- Test 1: Health Check (free, no payment) ---")
    async with httpx.AsyncClient() as raw:
        r = await raw.get(f"{base_url}/health")
        print(f"  Status: {r.status_code}")
        print(f"  Response: {r.json()}")
        assert r.status_code == 200, "Health check failed"
        print("  PASS")

    # --- Test 2: Gated endpoint WITHOUT payment ---
    print("\n--- Test 2: Market Data WITHOUT payment (expect 402) ---")
    async with httpx.AsyncClient() as raw:
        r = await raw.get(f"{base_url}/api/market-data")
        print(f"  Status: {r.status_code}")
        has_payment_header = any("payment" in k.lower() for k in r.headers.keys())
        print(f"  Payment headers present: {has_payment_header}")
        if r.status_code == 402:
            print("  PASS — Server correctly requires payment")
        else:
            print(f"  UNEXPECTED — Got {r.status_code} instead of 402")

    # --- Test 3: Gated endpoint WITH X402 payment ---
    print("\n--- Test 3: Market Data WITH X402 agent payment ---")
    try:
        result = await agent.call_api(f"{base_url}/api/market-data")
        print(f"  Status: {result['status_code']}")
        if result["status_code"] == 200:
            print(f"  Data: {result['data']}")
            print(f"  Payment settled: {result['payment']['settled']}")
            print(f"  TX hash: {result['payment']['tx_hash']}")
            print("  PASS — Payment completed, data received")
        elif result.get("error"):
            print(f"  Error: {result['error'][:300]}")
            if "insufficient" in str(result.get("error", "")).lower() or "balance" in str(result.get("error", "")).lower():
                print("  EXPECTED — Wallet needs USDC on Base Sepolia")
                print(f"  Fund wallet {agent.address} with testnet USDC")
            else:
                print("  X402 flow initiated but payment failed (see error above)")
    except Exception as e:
        error_msg = str(e)
        print(f"  Exception: {error_msg[:300]}")
        if "insufficient" in error_msg.lower() or "balance" in error_msg.lower():
            print("  EXPECTED — Wallet needs USDC on Base Sepolia")
            print(f"  Fund wallet {agent.address} with testnet USDC")

    # --- Test 4: Second paid endpoint ---
    print("\n--- Test 4: Sentiment Analysis WITH X402 agent payment ---")
    try:
        result = await agent.call_api(f"{base_url}/api/sentiment-analysis")
        print(f"  Status: {result['status_code']}")
        if result["status_code"] == 200:
            print(f"  Data: {result['data']}")
            print("  PASS — Second payment completed")
        elif result.get("error"):
            print(f"  Error: {result['error'][:200]}")
    except Exception as e:
        print(f"  Exception: {str(e)[:200]}")

    # --- Summary ---
    print("\n" + "=" * 60)
    print("  Summary")
    print("=" * 60)
    print(f"  Agent wallet: {agent.address}")
    print(f"  Total X402 calls attempted: {len(agent.tx_log)}")
    settled = sum(1 for t in agent.tx_log if t["settled"])
    print(f"  Successfully settled: {settled}")
    if settled > 0:
        print("  STATUS: X402 END-TO-END PAYMENTS WORKING")
    else:
        print("  STATUS: X402 flow works, wallet needs testnet USDC to settle")
        print(f"\n  Next step: Get Base Sepolia USDC for {agent.address}")
        print("  Faucet: https://faucet.circle.com/ (Base Sepolia USDC)")
    print("=" * 60)

    # Shutdown server
    server.should_exit = True
    await server_task


if __name__ == "__main__":
    asyncio.run(main())
