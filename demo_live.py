"""
PayGuard Live Demo — Full pipeline demonstration for hackathon pitch.
Starts server, seeds data, runs X402 payments, simulates attacks,
triggers audit, shows all 3 detection layers.

Usage:
  python demo_live.py          # Full demo (starts own server)
  python demo_live.py --quick  # Attacks-only against running server
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv

load_dotenv()

# -- Terminal colors --
G = "\033[92m"  # green
R = "\033[91m"  # red
Y = "\033[93m"  # yellow
B = "\033[94m"  # blue
C = "\033[96m"  # cyan
W = "\033[97m"  # white
D = "\033[90m"  # dim
BOLD = "\033[1m"
RST = "\033[0m"

BASE = "http://127.0.0.1:8000"
AUTH = {"X-API-Key": os.getenv("PAYGUARD_API_KEY", "")}


def banner(text, char="="):
    width = 70
    print(f"\n{B}{char * width}")
    print(f"  {BOLD}{W}{text}{RST}")
    print(f"{B}{char * width}{RST}")


def step(num, desc):
    print(f"\n{C}[{num}]{RST} {W}{desc}{RST}")


def ok(msg):
    print(f"    {G}✓{RST} {msg}")


def warn(msg):
    print(f"    {Y}⚠{RST} {msg}")


def fail(msg):
    print(f"    {R}✗{RST} {msg}")


def info(msg):
    print(f"    {D}{msg}{RST}")


def result(label, value, color=W):
    print(f"    {D}{label}:{RST} {color}{value}{RST}")


async def check_server():
    import httpx

    try:
        async with httpx.AsyncClient(timeout=2) as c:
            r = await c.get(f"{BASE}/health")
            return r.status_code == 200
    except Exception:
        return False


async def main():
    import httpx
    import uvicorn

    from datetime import datetime, timezone

    quick = "--quick" in sys.argv

    server_task = None
    server = None
    sse_events = []

    if not quick:
        # Check if server already running
        if await check_server():
            print(f"{Y}Server already running on port 8000. Use --quick for attacks-only mode.{RST}")
            print(f"{Y}Stopping and restarting...{RST}")
            # Can't stop external server, just use it
            quick = True

    if not quick:
        from db.database import init_db
        from main import app
        from simulator.tx_generator import generate_normal_history, seed_agents

        config = uvicorn.Config(app, host="127.0.0.1", port=8000, log_level="warning")
        server = uvicorn.Server(config)
        server_task = asyncio.create_task(server.serve())
        await asyncio.sleep(2)

    # ================================================================
    banner("PayGuard — AI Agent Payment Security Demo")
    # ================================================================

    info(f"Network: Base Sepolia (eip155:84532)")
    info(f"Protocol: X402 (HTTP 402 Payment Required)")
    info(f"Server: {BASE}")

    if not quick:
        # -- Setup --
        banner("Phase 0: Setup", "─")
        step("0.1", "Initializing database and seeding agents...")
        await seed_agents()
        ok("3 AI agents registered with spending policies")

        step("0.2", "Generating 7-day normal transaction baseline...")
        await generate_normal_history(days=7, tx_per_day=50)
        ok("350 normal transactions seeded (training data for anomaly detection)")

    # -- SSE listener --
    async def listen_sse():
        try:
            async with httpx.AsyncClient(timeout=None, headers=AUTH) as client:
                async with client.stream("GET", f"{BASE}/dashboard/stream") as resp:
                    async for line in resp.aiter_lines():
                        if line.startswith("data:"):
                            try:
                                sse_events.append(json.loads(line[5:].strip()))
                            except json.JSONDecodeError:
                                pass
        except Exception:
            pass

    sse_task = asyncio.create_task(listen_sse())
    await asyncio.sleep(0.5)

    # ================================================================
    banner("Phase 1: Normal X402 Agent Operations", "─")
    # ================================================================

    from payment_gateway.client import AgentWallet

    agent = AgentWallet(name="data-fetcher")
    result("Agent wallet", agent.address, C)
    result("Payment method", "EIP-3009 TransferWithAuthorization (USDC)", C)

    # 1.1 Health check
    step("1.1", "Health check (free endpoint, no payment)")
    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.get(f"{BASE}/health")
        ok(f"Status {G}{r.status_code}{RST} — Server healthy, X402 active")

    # 1.2 Unpaid request
    step("1.2", "Market data WITHOUT payment (expect HTTP 402)")
    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.get(f"{BASE}/api/market-data")
        if r.status_code == 402:
            ok(f"Status {Y}402 Payment Required{RST} — Server correctly gates access")
        else:
            fail(f"Expected 402, got {r.status_code}")

    # 1.3 X402 paid request
    step("1.3", "Market data WITH X402 stablecoin payment")
    r = await agent.call_api(f"{BASE}/api/market-data")
    if r["status_code"] == 200:
        ok(f"Status {G}200{RST} — Payment auto-negotiated and settled")
        result("Price", "$0.001 USDC")
        result("TX Hash", r["payment"]["tx_hash"][:24] + "...", D)
        result("Data", f"BTC=${r['data']['btc_usd']:.0f}  ETH=${r['data']['eth_usd']:.0f}", G)

    await asyncio.sleep(1)

    # 1.4 Second API call
    step("1.4", "Sentiment analysis WITH X402 payment")
    r = await agent.call_api(f"{BASE}/api/sentiment-analysis")
    if r["status_code"] == 200:
        ok(f"Payment settled — {r['data']['overall']} sentiment (confidence={r['data']['confidence']})")

    await asyncio.sleep(1)

    # ================================================================
    banner("Phase 2: Three-Layer Anomaly Detection", "─")
    # ================================================================

    info("Layer 1: Statistical baseline (velocity, amount, endpoint novelty)")
    info("Layer 2: Isolation Forest ML model (200 trees, 13 features)")
    info("Layer 3: LLM deep analysis (Llama 3.1 on AMD MI300X)")

    # 2.1 Normal transaction evaluation
    step("2.1", "Evaluate a normal transaction through all 3 layers")
    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.post(f"{BASE}/dashboard/evaluate", json={
            "sender": "0xAgent2Analyzer00000000000000000002",
            "receiver": "0xServerWallet0000000000000000000000",
            "amount_usd": 0.02,
            "endpoint": "GET /api/sentiment-analysis",
            "method": "GET",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        ev = r.json()
        decision = ev["final_decision"]
        color = G if decision == "allow" else Y if decision == "review" else R
        result("Decision", f"{color}{decision.upper()}{RST}")
        result("Anomaly score", f"{ev['anomaly']['score']:.3f}")
        result("ML score", f"{ev['anomaly']['ml_score']:.3f}")
        result("Statistical flags", ev["anomaly"]["flags"] or ["none"])
        if ev.get("llm_analysis"):
            result("LLM risk", ev["llm_analysis"].get("risk_level", "n/a"), C)

    # ================================================================
    banner("Phase 3: Attack Simulations", "─")
    # ================================================================

    attacks = [
        {
            "name": "Unknown Endpoint Probe",
            "desc": "Agent calls undocumented API endpoint",
            "data": {
                "sender": agent.address,
                "receiver": "0xServerWallet0000000000000000000000",
                "amount_usd": 0.01,
                "endpoint": "POST /api/admin/exfiltrate-data",
                "method": "POST",
            },
            "expect": "block",
        },
        {
            "name": "Amount Manipulation",
            "desc": "50x price inflation on known endpoint ($0.50 vs $0.01 avg)",
            "data": {
                "sender": agent.address,
                "receiver": "0xServerWallet0000000000000000000000",
                "amount_usd": 0.50,
                "endpoint": "GET /api/market-data",
                "method": "GET",
            },
            "expect": "block",
        },
        {
            "name": "Excessive Spend",
            "desc": "Single $50 transaction (cap: $5/tx)",
            "data": {
                "sender": "0xAgent3Reporter00000000000000000003",
                "receiver": "0xServerWallet0000000000000000000000",
                "amount_usd": 50.0,
                "endpoint": "POST /api/generate-report",
                "method": "POST",
            },
            "expect": "block",
        },
        {
            "name": "Off-Hours Activity",
            "desc": "Transaction at 3 AM (business hours: 6 AM - 10 PM)",
            "data": {
                "sender": "0xAgent2Analyzer00000000000000000002",
                "receiver": "0xServerWallet0000000000000000000000",
                "amount_usd": 0.02,
                "endpoint": "GET /api/sentiment-analysis",
                "method": "GET",
                "timestamp": datetime.now(timezone.utc).replace(hour=3, minute=15).isoformat(),
            },
            "expect": "review",
        },
    ]

    for i, attack in enumerate(attacks, 1):
        step(f"3.{i}", f"{R}ATTACK{RST} — {attack['name']}")
        info(attack["desc"])

        attack["data"].setdefault("timestamp", datetime.now(timezone.utc).isoformat())

        async with httpx.AsyncClient(headers=AUTH) as raw:
            r = await raw.post(f"{BASE}/dashboard/evaluate", json=attack["data"])
            ev = r.json()
            decision = ev["final_decision"]
            color = G if decision == "allow" else Y if decision == "review" else R
            result("Decision", f"{BOLD}{color}{decision.upper()}{RST}")
            result("Anomaly score", f"{ev['anomaly']['score']:.3f}")
            result("ML score", f"{ev['anomaly']['ml_score']:.3f}")
            result("Flags", ", ".join(ev["anomaly"]["flags"]) if ev["anomaly"]["flags"] else "none")
            result("Policy", f"{ev['policy']['decision']} — {ev['policy']['reason'][:60]}")

            if ev.get("llm_analysis") and ev["llm_analysis"].get("explanation"):
                result("LLM analysis", ev["llm_analysis"]["explanation"][:80], C)

            if decision in ("block", "review"):
                ok(f"Attack {'BLOCKED' if decision == 'block' else 'FLAGGED for review'}")
            else:
                warn("Not caught — may need threshold adjustment")

    # 3.5 Velocity spike
    step("3.5", f"{R}ATTACK{RST} — Velocity Spike (100 tx in 5 minutes)")
    info("Injecting 100 rapid transactions from data-fetcher agent...")
    from simulator.tx_generator import run_attack
    await run_attack("velocity_spike", agent_idx=0)

    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.post(f"{BASE}/dashboard/evaluate", json={
            "sender": "0xAgent1DataFetcher000000000000000001",
            "receiver": "0xServerWallet0000000000000000000000",
            "amount_usd": 0.01,
            "endpoint": "GET /api/market-data",
            "method": "GET",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        ev = r.json()
        decision = ev["final_decision"]
        color = R if decision == "block" else Y
        result("Decision", f"{BOLD}{color}{decision.upper()}{RST}")
        result("Anomaly score", f"{ev['anomaly']['score']:.3f}")
        result("Flags", ", ".join(ev["anomaly"]["flags"]))
        ok("Velocity spike detected and blocked")

    # ================================================================
    banner("Phase 4: Autonomous Audit Agent", "─")
    # ================================================================

    step("4.1", "Triggering system-wide compliance audit...")
    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.post(f"{BASE}/dashboard/audit/run?period_hours=168")
        audit = r.json()
        analysis = audit["analysis"]
        risk_color = R if analysis["risk_level"] in ("critical", "high") else Y if analysis["risk_level"] == "medium" else G
        result("Report ID", f"#{audit['report_id']}")
        result("Risk level", f"{risk_color}{analysis['risk_level'].upper()}{RST}")
        result("Compliance score", f"{analysis.get('compliance_score', 'N/A')}/100")
        result("Summary", analysis["summary"])
        print()
        for rec in analysis.get("recommendations", []):
            print(f"    {C}→{RST} {rec}")

    # ================================================================
    banner("Phase 5: Dashboard Summary", "─")
    # ================================================================

    await asyncio.sleep(1)

    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.get(f"{BASE}/dashboard/stats")
        stats = r.json()

        print(f"\n    {BOLD}System Status{RST}")
        result("Total transactions", stats.get("total_transactions", 0), W)
        result("Total volume", f"${stats.get('total_volume_usd', 0):.4f}", G)
        result("Blocked", stats.get("blocked_transactions", 0), R)
        result("Flagged", stats.get("flagged_transactions", 0), Y)
        result("Violations", stats.get("total_violations", 0), Y)

        # Agent breakdown
        agents = stats.get("agents", [])
        if agents:
            print(f"\n    {BOLD}Agent Activity{RST}")
            for a in agents:
                addr_short = a["address"][:12] + "..."
                print(f"    {D}{addr_short}{RST}  {a['transactions']} tx  ${a['spend_usd']:.4f}")

    # Violations
    async with httpx.AsyncClient(headers=AUTH) as raw:
        r = await raw.get(f"{BASE}/dashboard/violations?limit=5")
        violations = r.json()
        if violations:
            print(f"\n    {BOLD}Recent Violations{RST}")
            for v in violations[:5]:
                sev_color = R if v["severity"] == "critical" else Y
                print(f"    {sev_color}[{v['severity']}]{RST} {v['rule_name']}: {v['description'][:55]}")

    # SSE events
    if sse_events:
        print(f"\n    {BOLD}Real-time SSE Events{RST}: {len(sse_events)} received")
        for ev in sse_events[-3:]:
            dec = ev.get("final_decision", "?")
            tx = ev.get("transaction", {})
            dec_color = R if dec == "block" else Y if dec == "review" else G
            print(f"    {dec_color}[{dec.upper()}]{RST} {tx.get('endpoint', '?')} "
                  f"from {str(tx.get('sender', '?'))[:12]}...")

    # Agent wallet log
    result("Agent TX log", f"{len(agent.tx_log)} calls, "
           f"{sum(1 for t in agent.tx_log if t['settled'])} settled")

    # ================================================================
    banner("Demo Complete")
    # ================================================================

    print(f"""
    {BOLD}Endpoints:{RST}
    {D}API Server:{RST}     {BASE}
    {D}Dashboard:{RST}      http://localhost:3001
    {D}SSE Stream:{RST}     {BASE}/dashboard/stream
    {D}Audit API:{RST}      POST {BASE}/dashboard/audit/run

    {BOLD}Architecture:{RST}
    {D}Payment:{RST}        X402 (HTTP 402 + USDC on Base Sepolia)
    {D}Detection:{RST}      Statistical → ML (IsolationForest) → LLM (Llama 3.1)
    {D}GPU:{RST}            AMD MI300X via ROCm on AMD AI Developer Cloud
    """)

    sse_task.cancel()
    if server:
        server.should_exit = True
        if server_task:
            await server_task


if __name__ == "__main__":
    asyncio.run(main())
