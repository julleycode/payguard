// Same origin: src/app/dashboard/[...path]/route.ts forwards to the PayGuard API
// and adds the API key on the server, so the key never reaches the browser.

import type {
  Agent,
  AuditReport,
  Demo,
  ReceiptCheck,
  ReceiptExport,
  Stats,
  Status,
  TimelineBucket,
  Transaction,
  Waiting,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function call<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(`/dashboard/${path}`, {
    method,
    cache: "no-store",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const { detail } = await res.json().catch(() => ({ detail: null }));
    const text = Array.isArray(detail)
      ? detail.map((d) => `${d.loc?.at(-1)}: ${d.msg}`).join(". ")
      : detail;
    throw new ApiError(res.status, text || `The server answered ${res.status}`);
  }
  return res.json();
}

const agentPath = (address: string) => `agents/${encodeURIComponent(address)}`;

export const api = {
  stats: () => call<Stats>("stats"),
  status: () => call<Status>("status"),
  transactions: () => call<Transaction[]>("transactions?limit=200"),
  agents: () => call<Agent[]>("agents"),
  waiting: () => call<Waiting[]>("approvals"),
  timeline: () => call<TimelineBucket[]>("timeline?hours=24"),
  answer: (id: string, approve: boolean) => call(`approvals/${id}`, "POST", { approve }),
  stop: (stopped: boolean) => call("stop", "POST", { stopped }),
  changeAgent: (address: string, changes: object) => call(agentPath(address), "PATCH", changes),
  createWallet: (wallet: object) =>
    call<{ address: string; token: string }>("wallets", "POST", wallet),
  receipts: (address: string) => call<ReceiptExport>(`receipts/${encodeURIComponent(address)}`),
  checkReceipts: (address: string) =>
    call<ReceiptCheck>(`receipts/${encodeURIComponent(address)}/check`),
  auditReports: () => call<AuditReport[]>("audit/reports?limit=5"),
  runAudit: () => call("audit/run?period_hours=24", "POST"),
  demo: () => call<Demo>("demo"),
  attack: (id: string) => call<{ result: string | null }>(`demo/${id}`, "POST"),
};
