# PayGuard

**AI-Powered Compliance Layer for Autonomous Agent Payments**

PayGuard monitors, analyzes, and secures AI agent financial transactions in real-time using a three-layer anomaly detection pipeline powered by AMD MI300X GPUs.

Built for the [AMD Developer Hackathon: Act II](https://lablab.ai) — combining **Track 1** (AI Agents & Agentic Workflows) with **Track 2** (X402 Payments / Financial Operations).

---

## What It Does

AI agents increasingly make autonomous payments — calling APIs, purchasing data feeds, settling micropayments. **PayGuard** ensures these transactions are safe, compliant, and auditable.

**The Problem:** Autonomous agents can be exploited — prompt injection attacks, compromised wallets, infinite loops, and price manipulation can drain funds without human oversight.

**The Solution:** A three-layer AI security pipeline that evaluates every transaction in real-time:

1. **Statistical Baseline** — Velocity tracking, amount analysis, endpoint novelty detection, off-hours flagging
2. **ML Anomaly Detection** — Isolation Forest model (200 trees, 13 features) trained on normal transaction patterns
3. **LLM Deep Analysis** — Llama 3.1 on AMD MI300X provides explainable risk assessment for flagged transactions

## Architecture

```
Agent Wallet ──► X402 Payment ──► PayGuard Pipeline ──► Allow/Block/Review
     │               │                   │
     │          HTTP 402 +          ┌─────┴─────┐
     │          USDC on Base        │           │
     │                         Statistical   ML Model
     │                         Baseline    (IsolationForest)
     │                              │           │
     │                              └─────┬─────┘
     │                                    │
     │                              LLM Analysis
     │                           (Llama 3.1 on MI300X)
     │                                    │
     │                              ┌─────┴─────┐
     │                              │           │
     │                          Orchestrator  Auditor
     │                              │         Agent
     │                              │           │
     └──────────────────────────────┴───── Dashboard
                                     (Next.js Real-time)
```

## Key Features

- **X402 Payment Gateway** — HTTP 402 protocol for stablecoin micropayments (USDC on Base Sepolia)
- **Policy Engine** — Configurable rules: daily caps, per-tx limits, velocity limits, endpoint allowlists
- **ML Anomaly Scorer** — Isolation Forest trained on 1120 normal transactions, 99.8% attack detection rate
- **LLM Risk Analyzer** — Natural language explanations for every flagged transaction
- **Autonomous Auditor** — Generates compliance reports with risk scoring and recommendations
- **Real-time Dashboard** — Live transaction feed via SSE, anomaly charts, agent monitoring, audit reports
- **5 Attack Types Detected** — Unknown endpoints, amount manipulation, velocity spikes, excessive spend, off-hours activity

## Tech Stack

| Component | Technology |
|-----------|-----------|
| GPU | AMD MI300X (ROCm) on AMD AI Developer Cloud |
| LLM | Llama 3.1 8B Instruct (open-source, MIT-compatible) |
| ML | scikit-learn Isolation Forest + StandardScaler |
| Payments | X402 by Coinbase (HTTP 402 + EIP-3009 USDC) |
| Backend | FastAPI + SQLAlchemy async + aiosqlite |
| Frontend | Next.js 16 + Tailwind CSS + Recharts |
| Real-time | Server-Sent Events (SSE) |
| Network | Base Sepolia (eip155:84532) |

## Quick Start

### Prerequisites

- Python 3.12+
- Node.js 18+
- [uv](https://docs.astral.sh/uv/) (recommended) or pip

### Setup

```bash
# Clone and enter project
git clone https://github.com/YOUR_USERNAME/payguard.git
cd payguard

# Create Python environment
uv venv .venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# Configure environment
cp .env.example .env
# Edit .env with your wallet keys (see below)

# Train the ML model
python scripts/train_model.py

# Install dashboard dependencies
cd dashboard && npm install && cd ..
```

### Generate Wallets

```python
python -c "
from eth_account import Account
for name in ['Server', 'Agent']:
    a = Account.create()
    print(f'{name}: Address={a.address} Key={a.key.hex()}')
"
```

Add the generated addresses and keys to your `.env` file.

### Run

```bash
# Option 1: Start both servers
./start.sh

# Option 2: Start separately
python -m uvicorn main:app --port 8000  # API server
cd dashboard && npm run dev -- -p 3001  # Dashboard
```

### Demo

```bash
# Full demo (starts server, seeds data, runs attacks)
python demo_live.py

# Quick demo against running server
python demo_live.py --quick
```

## Tests

```bash
python -m pytest
```

The suite signs real X402 payments and runs them through the server against a local
facilitator that checks signatures, amounts, nonces and balances. Only the chain is faked.

## Running in Production

PayGuard decides **before** settlement: a blocked payment gets HTTP 402, no data is returned
and no money moves. If the evaluation itself fails, the payment is denied. `review` payments
go through and are flagged.

1. In `.env` set `TESTNET_MODE=false`, `NETWORK`, a `FACILITATOR_URL` that supports that
   network, `SERVER_EVM_ADDRESS`, `PAYGUARD_API_KEY` and `DASHBOARD_PASSWORD`. The server
   refuses to start on an unsafe combination.
2. Run **one** API process (`uvicorn main:app`, no `--workers`). Spending caps are protected by
   an in-process lock, so several processes could together exceed a cap.
3. Build the dashboard with `npm run build` and run `npm start -- -p 3001`. It reads
   `PAYGUARD_API_URL`, `PAYGUARD_API_KEY` and `DASHBOARD_PASSWORD` from its environment.
4. Put both behind HTTPS and add rate limiting there; PayGuard has none.
5. Back up the SQLite file, and watch for `Settlement outcome unknown` in the logs: those rows
   stay `pending`, count towards the caps, and need a manual check on chain.

Per-agent limits live in `agent_profiles` (`daily_cap`, `max_per_tx`, `status`). Any status other
than `active` blocks the agent. Agents without a profile get the defaults in `engine/rules.py`.

## Project Structure

```
payguard/
├── main.py                    # Unified server: X402 + PayGuard + dashboard API
├── demo_live.py               # Live demo script (5 phases)
├── start.sh                   # Launch both servers
│
├── payment_gateway/
│   ├── client.py              # AgentWallet (x402 client)
│   ├── server.py              # Standalone X402 server
│   ├── guard.py               # Approves or denies each payment before settlement
│   └── monitor.py             # Payload helpers
│
├── engine/
│   ├── rules.py               # Policy engine (caps, velocity, allowlists)
│   ├── detector.py            # 3-layer anomaly detection orchestrator
│   ├── features.py            # 13-feature extraction pipeline
│   ├── ml_scorer.py           # Isolation Forest model wrapper
│   ├── llm_analyzer.py        # LLM risk analysis (MI300X / mock)
│   └── reporter.py            # Audit report generation
│
├── agents/
│   ├── orchestrator.py        # Central coordinator (policy + anomaly + LLM)
│   ├── auditor_agent.py       # Autonomous compliance auditor
│   ├── anomaly_agent.py       # ML anomaly detection agent
│   └── policy_agent.py        # Policy enforcement agent
│
├── db/
│   ├── models.py              # Transaction, AgentProfile, Violation, AuditReport
│   └── database.py            # Async SQLAlchemy + aiosqlite
│
├── api/
│   └── routes.py              # Dashboard REST API + SSE stream + audit endpoints
│
├── scripts/
│   └── train_model.py         # ML model training pipeline
│
├── simulator/
│   └── tx_generator.py        # Transaction + attack simulator
│
├── dashboard/                 # Next.js 16 frontend
│   └── src/
│       ├── components/        # StatsCards, TransactionTable, LiveFeed, etc.
│       └── lib/               # API client, types
│
└── models/                    # Trained ML model artifacts (.joblib)
```

## ML Model Details

**Algorithm:** Isolation Forest (200 estimators, contamination=0.05)

**13 Features:**
| Category | Features |
|----------|----------|
| Velocity | `velocity_1h`, `velocity_15m`, `velocity_5m` |
| Amount | `amount_usd`, `amount_ratio` (vs avg), `amount_vs_max` |
| History | `total_tx_history`, `endpoint_frequency`, `unique_endpoints` |
| Binary | `is_new_endpoint`, `is_off_hours` |
| Temporal | `hour_of_day`, `day_of_week` |

**Training Results:**
- Normal accuracy: 95.0% (1064/1120)
- Attack detection: 99.8% (489/490)
- Attack score range: [-0.114, 0.087] (anomalous)
- Normal score range: [-0.087, 0.145] (clean)

## API Endpoints

### Paid (X402-gated)
| Endpoint | Price | Description |
|----------|-------|-------------|
| `GET /api/market-data` | $0.001 | Crypto market prices |
| `GET /api/sentiment-analysis` | $0.002 | Market sentiment |
| `POST /api/generate-report` | $0.005 | Analysis report |

### Dashboard
Send `X-API-Key` when `PAYGUARD_API_KEY` is set.

| Endpoint | Description |
|----------|-------------|
| `GET /dashboard/stats` | System statistics |
| `GET /dashboard/transactions` | Transaction history |
| `GET /dashboard/agents` | Agent profiles |
| `GET /dashboard/violations` | Policy violations |
| `GET /dashboard/timeline` | Time-series chart data |
| `GET /dashboard/stream` | SSE real-time events |
| `POST /dashboard/evaluate` | Dry-run evaluation (nothing is paid or stored as history) |
| `POST /dashboard/audit/run` | Trigger compliance audit |
| `GET /dashboard/audit/reports` | Audit report history |

## How X402 Works

1. Agent requests a paid API endpoint
2. Server responds with **HTTP 402** + payment requirements (price, wallet, network)
3. Agent signs a USDC transfer via **EIP-3009** (TransferWithAuthorization)
4. **PayGuard evaluates the payment** through all 3 detection layers and blocks it if needed
5. The payment settles on Base Sepolia (skipped when `TESTNET_MODE=true`)
6. Server delivers the API response

## License

MIT
