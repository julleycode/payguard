# PayGuard dashboard

Next.js 16 front end for the PayGuard API: payments at the gate, agents and their limits, and
signed receipts. See the [main README](../README.md) for the whole system.

```bash
npm install
npm run dev -- -p 3001
```

It reads `PAYGUARD_API_URL` (default `http://localhost:8000`), `PAYGUARD_API_KEY` and
`DASHBOARD_PASSWORD` from its environment. The browser only talks to this server, which adds the
API key, so the key never reaches the page. `PAYGUARD_DEMO=true` is set by `scripts/demo.py` and
shows the attacks.
