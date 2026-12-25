# Hackathon submission

Text to copy into the form, a script for the live demo, and answers to the questions judges ask.
Demo video: [demo.mp4](demo.mp4) (about one minute, captions, no sound).

## One line

PayGuard is a wallet for AI agents that cannot be talked into emptying itself.

## Short description

AI agents can pay now, so they can be tricked into paying. In October 2026 researchers published
[25 flaws in the x402 payment SDKs](https://thehackernews.com/2026/10/critical-x402-sdk-flaw-could-let.html);
in the worst case a server could name any price and the agent would sign it.

PayGuard keeps the key and gives the agent a token. Each payment is simulated against the live
chain and judged by what it does, not by what the agent or the website says. Unknown recipients,
rigged swaps and unlimited approvals are never signed. Large payments wait for a person. Every
decision leaves a signed receipt that names the exact rules in force.

It works with any x402 API, USDC transfers and Uniswap swaps on Base, and connects to Claude,
Cursor and other MCP clients.

## Live demo, two minutes

Start `python scripts/demo.py` ten minutes early. It needs the internet for the copy of Base.

| Time | Do | Say |
|---|---|---|
| 0:00 | Payments page | "These agents are paying on a copy of Base. Every line is a payment, and it has to get through this gate." |
| 0:15 | An API asks for the whole wallet | "This is the flaw published in October. The API asks for everything. Nothing is signed." |
| 0:35 | A swap that pays out to someone else | "This is a normal Uniswap trade, except for who gets the money. You only see that if you run it first, so we do." |
| 0:55 | An unusually large invoice, then Approve | "This may be fine. The agent does not get to decide that. I do." |
| 1:15 | Someone copied a private key | "This one we cannot prevent, and we say so. We notice it on the chain, freeze the wallet and book the loss." |
| 1:35 | Proof page | "Each decision is signed together with the rules behind it. Change one, and the chain breaks." |
| 1:50 | Agents page, New agent | "Any MCP client gets a wallet like this. It gets a token, never the key." |

Then offer a judge the mouse: "Pick an attack yourself."

## Questions to expect

**Wallets already have spending limits. Why this?**
A limit says how much. It does not see that a swap pays someone else, or that an approval lets a
contract take the money later. PayGuard simulates the transaction and counts what leaves the
wallet and what could still leave it.

**Can the model be talked around?**
The model is not asked. Rules decide, and the optional LLM can only make the result stricter.

**What if PayGuard is hacked?**
Then the working balances are at risk: the server holds the keys, encrypted with a key that is
not in the database. Keep only small balances there. A hardware or MPC signer is the next step.

**Can the operator fake the receipts?**
Yes, whoever has the server's key can sign a new history. Keep the latest hash somewhere else and
a changed history no longer matches it.

**How good is the anomaly detection?**
It is measured on simulated traffic only (see the README), so it supports the rules. It does not
replace them.

**What is real in the demo?**
The contracts, the prices, the signatures and every decision. The chain is a local copy, the
agents follow a script, and the older payments in the chart are samples and say so.

**Does it run in production?**
It has not handled real money yet. Payments and swaps are tested against the real contracts on
local copies of Base, and the test suite runs on SQLite and PostgreSQL.

## Before submitting

- Use only claims from this page or the README; both are kept to what was tested.
- Say what existed before the event if the rules ask for new work.
- Real payments on a public deployment count for more than anything on this page.
