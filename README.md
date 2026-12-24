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
2. **ML Anomaly Detection** — Isolation Forest model (200 trees, 6 features) trained on normal transaction patterns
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
- **ML Anomaly Scorer** — Isolation Forest plus deviation from normal, see [ML Model Details](#ml-model-details)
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
| Backend | FastAPI + SQLAlchemy async, SQLite or PostgreSQL |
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
Set `TEST_DATABASE_URL` to also run it on PostgreSQL; the tables in that database are dropped.

## Running in Production

PayGuard decides **before** settlement: a blocked payment gets HTTP 402, no data is returned
and no money moves. If the evaluation itself fails, the payment is denied. `review` payments
go through and are flagged.

1. In `.env` set `TESTNET_MODE=false`, `NETWORK`, a `FACILITATOR_URL` that supports that
   network, `SERVER_EVM_ADDRESS`, `PAYGUARD_API_KEY` and `DASHBOARD_PASSWORD`. The server
   refuses to start on an unsafe combination.
2. With SQLite, run one API process; a second one refuses to start. For several, install
   `".[postgres]"`, set `DATABASE_URL=postgresql://...` and use `uvicorn main:app --workers N`.
   Caps, replay protection and the live feed then work across processes. Each process opens up
   to `DB_MAX_CONNECTIONS` (20) connections, so with PostgreSQL's default limit of 100 run at
   most 4, or change either setting.
3. Build the dashboard with `npm run build` and run `npm start -- -p 3001`. It reads
   `PAYGUARD_API_URL`, `PAYGUARD_API_KEY` and `DASHBOARD_PASSWORD` from its environment.
4. Put both behind HTTPS. The API allows `RATE_LIMIT_PER_MINUTE` requests per client IP and
   process. Start uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy IP>` so it sees the
   real client address.
5. Back up the database. Payments whose outcome is unknown stay `pending` and count towards the
   caps until PayGuard has looked them up on chain, a few minutes later. Outside Base and Base
   Sepolia this needs `PAYMENT_RPC_URL`.

`python scripts/onchain_check.py` checks real USDC transfers on a local copy of Base Sepolia. It
needs [Foundry's anvil](https://getfoundry.sh), but no funded wallet.

### Data licences

The paid endpoints only use sources that may be used in a paid service:

- **Prices** are read from Uniswap v3 pools on the public Base blockchain. BTC is the price of
  cbBTC. Do not switch to an exchange API without checking its terms:
  [Coinbase's](https://www.coinbase.com/legal/market_data) forbid passing on its data or
  anything derived from it.
- **Sentiment** comes from [alternative.me](https://alternative.me/crypto/fear-and-greed-index/),
  which allows commercial use if the source is named next to the data. Keep the `source` field
  visible wherever you show it.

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
│   ├── reconcile.py           # Looks up unclear payments on chain
│   └── monitor.py             # Payload helpers
│
├── engine/
│   ├── rules.py               # Policy engine (caps, velocity, allowlists)
│   ├── detector.py            # 3-layer anomaly detection orchestrator
│   ├── features.py            # Feature extraction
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
│   ├── database.py            # Async SQLAlchemy setup
│   └── locks.py               # Per-agent locks
│
├── api/
│   ├── paid.py                # X402-gated endpoints
│   ├── events.py              # Live events, across processes on PostgreSQL
│   ├── rate_limit.py          # Per-client request limit
│   └── routes.py              # Dashboard REST API + SSE stream + audit endpoints
│
├── services/
│   ├── market.py              # Price and sentiment sources
│   └── rpc.py                 # Blockchain node calls
│
├── scripts/
│   ├── onchain_check.py       # Real USDC transfers on a local copy of Base Sepolia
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

**Isolation Forest (200 trees) plus the largest deviation from normal**, on six log-scaled
features: calls in the last 5, 15 and 60 minutes, calls compared with the agent's usual rate, and
the amount compared with the average and the maximum for that endpoint.

`python scripts/train_model.py` trains the model and prints these results. They come from 30
**simulated** agents that were not used for training:

| Synthetic traffic, ML layer alone | Result |
|---|---|
| False alarms on normal payments | 0.6% |
| Payments flagged: loop / burst | 95% / 92% |
| Payments flagged: price x2, x5, x50 | 100% |
| Payments flagged: slow drain | 86% |

Real traffic will differ, so retrain and measure again on your own history before relying on
these numbers. The model can only send a payment to review; rules and the LLM layer block.

The LLM can raise the risk of a payment but never lower it below the built-in rules, because text
inside a transaction can manipulate a model.

## API Endpoints

### Paid (X402-gated)
| Endpoint | Price | Description |
|----------|-------|-------------|
| `GET /api/market-data` | $0.001 | Live BTC and ETH prices (Uniswap on Base) |
| `GET /api/sentiment-analysis` | $0.002 | Crypto Fear \& Greed index (alternative.me) |
| `POST /api/generate-report` | $0.005 | 24-hour change, range and risk level |

If a data source is down, the endpoint answers 503 and the agent is not charged.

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
