import type { Transaction } from "./types";

export function money(usd: number): string {
  if (usd > 0 && usd < 0.0001) return "< $0.0001";
  const digits = usd !== 0 && Math.abs(usd) < 0.01 ? 4 : 2;
  return usd.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: digits === 4 ? 3 : 2,
    maximumFractionDigits: digits,
  });
}

export const short = (address: string) =>
  address.length > 14 ? `${address.slice(0, 6)}…${address.slice(-4)}` : address || "unknown";

/** Known addresses inside a sentence read better as names. */
export const named = (text: string, name: (address: string) => string) =>
  text.replace(/0x[0-9a-fA-F]{40}/g, name);

export const clock = (time: string) =>
  new Date(time).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });

const NETWORKS: Record<string, string> = {
  "eip155:8453": "Base",
  "eip155:84532": "Base Sepolia testnet",
  "eip155:11155111": "Sepolia testnet",
};
export const networkName = (id: string) => NETWORKS[id] ?? id;

export type Outcome = "passed" | "sending" | "stopped" | "held" | "released" | "outside";

export function outcome(tx: Transaction): Outcome {
  if (tx.method === "OUTSIDE") return "outside";
  if (tx.status === "blocked") return "stopped";
  if (tx.status === "held") return "held";
  if (tx.status === "failed") return "released";
  return tx.status === "pending" ? "sending" : "passed";
}

// What a reader needs to know first; the full text is one click away
const REASONS: Record<string, string> = {
  recipient_not_allowed: "Recipient is not on the list",
  max_per_transaction: "Over the limit per payment",
  daily_spending_cap: "Over the daily limit",
  bad_swap: "The swap returns too little",
  approval_too_large: "Asks for too much access",
  spender_not_allowed: "Gives a stranger access to the wallet",
  contract_not_allowed: "Contract is not on the list",
  unpriced_asset: "Moves a token of unknown value",
  emergency_stop: "All payments are stopped",
  agent_status: "This agent is frozen",
};

export function reasons(text: string | null): { rule: string; detail: string }[] {
  return (text ?? "")
    .split("; ")
    .filter(Boolean)
    .map((part) => {
      const [, rule, detail] = part.match(/^\[(\w+)\] (.*)$/) ?? [null, "", part];
      return { rule: rule ?? "", detail: detail ?? part };
    });
}

export function mainReason(text: string | null): string {
  if (text?.startsWith("Anomaly detection")) return "Not like its usual payments";
  const [first] = reasons(text);
  return first ? (REASONS[first.rule] ?? first.detail) : "Not allowed";
}

export function kind(tx: Transaction): string {
  if (tx.method === "OUTSIDE") return "Sent without PayGuard";
  if (tx.method === "TRANSFER") return "Transfer";
  if (tx.method === "CALL") return "Contract call";
  if (tx.method === "SIGN") return "Paid API call";
  if (tx.method === "SAMPLE") return "Sample payment, not real";
  return tx.endpoint;
}
