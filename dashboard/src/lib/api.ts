const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`API ${path}: ${res.status}`);
  return res.json();
}

async function post<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(`API ${path}: ${res.status}`);
  return res.json();
}

import type {
  Agent,
  AuditReport,
  Stats,
  TimelineBucket,
  Transaction,
  Violation,
} from "./types";

export const api = {
  stats: () => get<Stats>("/dashboard/stats"),
  transactions: (params?: { limit?: number; flagged_only?: boolean; agent?: string }) => {
    const search = new URLSearchParams();
    if (params?.limit) search.set("limit", String(params.limit));
    if (params?.flagged_only) search.set("flagged_only", "true");
    if (params?.agent) search.set("agent", params.agent);
    const qs = search.toString();
    return get<Transaction[]>(`/dashboard/transactions${qs ? `?${qs}` : ""}`);
  },
  agents: () => get<Agent[]>("/dashboard/agents"),
  violations: (limit = 50) => get<Violation[]>(`/dashboard/violations?limit=${limit}`),
  timeline: (hours = 24) => get<TimelineBucket[]>(`/dashboard/timeline?hours=${hours}`),
  auditReports: () => get<AuditReport[]>("/dashboard/audit/reports"),
  runAudit: (hours = 24) => post<AuditReport>(`/dashboard/audit/run?period_hours=${hours}`),
  sseUrl: () => `${process.env.NEXT_PUBLIC_SSE_URL || "http://127.0.0.1:8000"}/dashboard/stream`,
};
