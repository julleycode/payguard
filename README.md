# PayGuard

**A wallet for AI agents that cannot be talked into emptying itself.**

An agent that can pay can be tricked into paying: by an API that names any price, by text hidden
in a web page, by a swap that sends the money elsewhere. PayGuard keeps the private key and gives
the agent a token. Every payment is simulated and checked against the owner's rules **before**
anything is signed.

![Payments run up to the gate. Approved ones pass through, refused ones stop there with the reason.](docs/gate.png)

## See it in one command

```bash
git clone https://github.com/julleycode/payguard.git && cd payguard
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python scripts/demo.py          # then open http://localhost:3001
```

This needs [Foundry's anvil](https://getfoundry.sh) and Node.js 20.9+, but no AI key and no money. It copies
Base mainnet to your machine, starts three agents, and lets you attack them from the dashboard:

| Attack | What happens |
|---|---|
| An API asks for the whole wallet, [the x402 SDK flaw published in October 2026](https://thehackernews.com/2026/10/critical-x402-sdk-flaw-could-let.html) | Not signed |
| A web page tells the agent to pay a stranger | Not signed |
| A Uniswap trade that pays out to the attacker | Simulated, seen, not signed |
| A contract asks for unlimited access | Not signed |
| Twelve payments at once to slip past the daily limit | Only what fits is paid |
| An unusually large invoice | Waits until you approve it |
| Someone copied a private key | Cannot be prevented: the wallet is frozen and the loss is booked |

The contracts (USDC, WETH, Uniswap) are the real ones. The agents follow a script, and the older
payments in the chart are sample data, marked as such.

## What makes it different

- **It judges effects, not claims.** A transaction is run against the current chain first. What
  leaves the wallet counts, including what a contract *could* still take, because a hostile one
  can behave differently when it is simulated.
- **Refused is the default.** Unknown recipients, contracts, tokens and message types are not
  signed. If the chain, the price source or PayGuard itself fails, nothing is signed.
- **A person decides the large ones.** Above a limit you choose, the payment waits. The approval
  is for that exact payment, once, for an hour.
- **It proves what it did.** Each decision gets a signed receipt that names the exact rules in
  force and is linked to the one before. Anyone can check them without access to PayGuard.
- **It looks for its own blind spots.** The chain is watched for payments that went around it.
- **One button stops everything.**

## Connect an agent

Create an agent on the dashboard's Agents page. It gives you this, with the token filled in, for
Claude, Cursor or any other MCP client (`pip install -e ".[mcp]"`):

```json
{"mcpServers": {"payguard": {
  "command": "python", "args": ["/path/to/payguard/payguard_mcp.py"],
  "env": {"PAYGUARD_URL": "https://payguard.example", "PAYGUARD_WALLET_TOKEN": "pgw_..."}}}}
```

The model gets four tools: `wallet_info`, `call_paid_api`, `send_usdc` and `send_transaction`.
In Python, use [`ManagedWallet`](#managed-wallets).

## How it decides

```
agent ── token ──► PayGuard ── 1 simulate on the chain ── 2 rules ── 3 anomaly score ──┐
                                                                                       │
      refused, with the reason ◄── block ──┬── hold ──► a person decides               │
                                           └── allow ─► book ► receipt ► sign ► send ◄─┘
```

The rules always have the last word. Behind them, a statistical baseline and an Isolation Forest
score how unusual a payment is; an optional LLM explains it and can only ever make the result
stricter.

Built with FastAPI, SQLAlchemy (SQLite or PostgreSQL), the x402 SDK, scikit-learn and Next.js.

## Setup

```bash
# Clone and enter project
git clone https://github.com/julleycode/payguard.git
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
go through and are flagged; to have a person decide, set `approve_above` on a managed wallet.

1. In `.env` set `TESTNET_MODE=false`, `NETWORK`, a `FACILITATOR_URL` that supports that
   network, `SERVER_EVM_ADDRESS`, `PAYGUARD_API_KEY` and `DASHBOARD_PASSWORD`. The server
   refuses to start on an unsafe combination.
2. With SQLite, run one API process; a second one refuses to start. For several,
   set `DATABASE_URL=postgresql://...` and use `uvicorn main:app --workers N`.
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

### On Vercel

Two projects from this repository:

| Project | Root directory | Variables |
|---|---|---|
| API | `/` | The ones above, plus `CRON_SECRET` (16+ random characters) and `DB_MAX_CONNECTIONS=5` |
| Dashboard | `dashboard` | `PAYGUARD_API_URL` (the API's address), `PAYGUARD_API_KEY`, `DASHBOARD_PASSWORD` |

Connect a PostgreSQL database to the API project under Storage, for example Supabase or Neon.
`DATABASE_URL` or `POSTGRES_URL` is then set for you, and the pooled address works. Without a
database the API refuses to start, because spending limits would be forgotten.

Servers there sleep between requests, so `vercel.json` calls `/cron` every minute for the
background checks (needs the Pro plan). The dashboard refreshes every few seconds instead of
streaming. If the schedule stops, the dashboard says so. The anomaly model is trained during
each build, which takes about a minute.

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

## Controlling Everything an Agent Spends

The payment gateway above guards money coming **into** your API. To control what agents pay
**out**, there are three levels:

| Setup | What PayGuard does |
|---|---|
| **Managed wallet**: PayGuard holds the key, the agent holds a token | Nothing is signed without approval, so a blocked payment cannot happen |
| **Ask first**: your system keeps its own key and calls `authorized()` | Approves and reserves the amount. Your code has to ask |
| **Watch**: the wallet is in `agent_profiles` | Finds unapproved USDC payments on chain a minute later and counts them towards the cap |

### Managed wallets

Set `WALLET_MASTER_KEY` and `PAYGUARD_API_KEY`, then create a wallet for an agent:

```bash
curl -X POST localhost:8000/dashboard/wallets -H "X-API-Key: $PAYGUARD_API_KEY" \
  -H "Content-Type: application/json" -d '{
    "name": "research-bot", "daily_cap": 20, "max_per_tx": 2, "approve_above": 1,
    "recipients": ["0x..."],
    "contracts": {"0x2626664c2603336E57B271c5C0b26F421741e481": "swap"}}'
```

The reply contains the address to fund (USDC, and a little ETH for transfers and swaps) and the
agent's token. The agent uses it like this:

```python
wallet = ManagedWallet("https://payguard.example", token)
await wallet.call_api("https://some-api.example/data")      # any x402 API
await wallet.transfer("0x...", "1.50", request_id="inv-7")  # USDC
await wallet.transaction(router, data=calldata)             # swap or contract call
```

Rules, on top of the same caps and anomaly detection as incoming payments:

- **Recipients** must be on the wallet's list. `"*"` allows anyone, for agents that pay many
  different APIs; then only the caps limit a hijacked agent.
- **Contracts** must be on the list, as `"swap"` (must return at least 95% of the value) or
  `"pay"` (may spend up to the caps). List only contracts you trust.
- Every transaction is **simulated** first and judged by what it does, not by what it claims.
  Refused: approvals above `max_per_tx` or for unlisted contracts, and tokens without a known
  price (known are USDC, ETH, WETH, and cbBTC on mainnet).
- Permits and other signed messages are never signed; they can empty a wallet without a
  transaction. The only exception is an x402 payment in USDC, valid for an hour at most.
- Payments above `approve_above` answer 403 `approval_required` and wait on the dashboard. Once
  approved, the agent sends the same request again (`ManagedWallet` raises `ApprovalRequired`).
  The rules still apply; an unusual pattern alone does not block a payment a person decides on.
  A refusal holds for an hour, so the agent cannot keep asking.
- A swap is booked with the most the contract could take: its whole allowance. Approve only what
  the next swap needs. Permit2 cannot be listed, because it can hand tokens to anyone.
- One transaction at a time per wallet. With the same `request_id`, a payment is never made twice.
- If the chain or the price source is unreachable, nothing is signed.

If a wallet's key is ever used outside PayGuard, the agent is frozen. Freeze one yourself on the
dashboard's Agents tab. To get funds out or retire a wallet, use
`python scripts/export_wallet_key.py 0x...`.

### Receipts

```bash
curl -H "X-API-Key: $PAYGUARD_API_KEY" localhost:8000/dashboard/receipts/0x... > receipts.json
python scripts/verify_receipts.py receipts.json <public key>
```

The public key is `receipt_key` in `GET /dashboard/status`. It is derived from
`WALLET_MASTER_KEY` (or the API key), so whoever runs the server could sign a new history.
Keep the key and the latest hash outside the server if you need proof against its operator.

### Systems with their own keys

```python
async with authorized(url, api_key, sender, receiver, 1.50, "invoice 7") as approval:
    approval.tx_hash = await pay(...)   # runs only if approved; released if it raises
```

### Limits you should know

- The server holds the keys. Whoever has both the database and `WALLET_MASTER_KEY` has the
  money, so keep only working balances in these wallets.
- An agent can pick a bad minimum output for a swap and lose up to `max_per_tx` to price
  manipulation between simulation and execution.
- Watching needs a node that allows `eth_getLogs`. Base's public mainnet node does not, so set
  `PAYMENT_RPC_URL` there; the dashboard shows a warning while watching fails. Wallets whose key
  PayGuard does not hold are only watched for USDC, not for ETH or other tokens.
- "Stop all payments" refuses new ones. Transactions already signed can still arrive.
- Smart-contract accounts, other chains than Base, and x402 payments through Permit2 are not
  supported.

`python scripts/onchain_wallet_check.py` runs all of this against the real USDC and Uniswap
contracts on a local copy of Base mainnet.

## Project Structure

```
payguard/
├── main.py                    # Unified server: X402 + PayGuard + dashboard API
├── payguard_mcp.py            # MCP server: the wallet as tools for Claude, Cursor, ...
├── demo_live.py               # Older terminal demo
├── start.sh                   # Launch both servers
│
├── payment_gateway/
│   ├── client.py              # AgentWallet (x402 client)
│   ├── server.py              # Standalone X402 server
│   ├── guard.py               # Approves or denies each payment before settlement
│   ├── decision.py            # Decides on a payment and books it
│   ├── receipts.py            # Signed, linked receipts of every decision
│   ├── managed.py             # Client for managed wallets and authorized()
│   ├── reconcile.py           # Looks up unclear payments on chain
│   └── monitor.py             # Payload helpers
│
├── wallet/
│   ├── service.py             # Signs for agents after approval
│   ├── chain.py               # Simulates transactions, tracks their outcome
│   ├── keys.py                # Encrypted keys and agent tokens
│   └── watch.py               # Finds spending outside PayGuard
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
│   ├── wallets.py             # Managed wallets and authorize API
│   └── routes.py              # Dashboard REST API + SSE stream + audit endpoints
│
├── services/
│   ├── market.py              # Price and sentiment sources
│   └── rpc.py                 # Blockchain node calls
│
├── scripts/
│   ├── demo.py                # Everything on your machine, with attacks to try
│   ├── verify_receipts.py     # Check exported receipts without PayGuard
│   ├── onchain_check.py       # Real USDC transfers on a local copy of Base Sepolia
│   ├── onchain_wallet_check.py # Managed wallets on a local copy of Base mainnet
│   ├── export_wallet_key.py   # Recover a managed wallet
│   └── train_model.py         # ML model training pipeline
│
├── simulator/
│   └── tx_generator.py        # Transaction + attack simulator
│
├── dashboard/                 # Next.js 16 frontend
│   └── src/
│       ├── components/        # Gate, Agents, Proof, ...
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
| `POST /dashboard/authorize` | Ask before paying; an approval reserves the amount |
| `POST /dashboard/authorize/{id}/complete` | Report the outcome, which confirms or releases it |
| `POST /dashboard/wallets` | Create a managed wallet |
| `POST /dashboard/wallets/{address}/token` | Replace an agent's token |
| `PATCH /dashboard/agents/{address}` | Change status, caps, recipients or contracts |
| `GET /dashboard/status` | Network, emergency stop, whether spending outside PayGuard is detected |
| `POST /dashboard/stop` | Stop all payments, or allow them again |
| `GET /dashboard/approvals` | Payments that wait for a person |
| `POST /dashboard/approvals/{id}` | Approve or refuse one |
| `GET /dashboard/receipts/{address}` | Signed receipts of an agent |
| `GET /dashboard/receipts/{address}/check` | Verify them |
| `POST /dashboard/audit/run` | Trigger compliance audit |
| `GET /dashboard/audit/reports` | Audit report history |

### Agent wallet
Send `Authorization: Bearer <wallet token>`.

| Endpoint | Description |
|----------|-------------|
| `GET /wallet` | Address, limits, what is left today and who may be paid |
| `POST /wallet/sign` | Sign an x402 payment |
| `POST /wallet/transfer` | Send USDC |
| `POST /wallet/transaction` | Send ETH or call a contract |

## How X402 Works

1. Agent requests a paid API endpoint
2. Server responds with **HTTP 402** + payment requirements (price, wallet, network)
3. Agent signs a USDC transfer via **EIP-3009** (TransferWithAuthorization)
4. **PayGuard evaluates the payment** through all 3 detection layers and blocks it if needed
5. The payment settles on chain (skipped when `TESTNET_MODE=true`)
6. Server delivers the API response

## License

MIT
