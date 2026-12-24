"use client";

import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type {
  Agent,
  AuditReport,
  Stats,
  TimelineBucket,
  Transaction,
  Violation,
} from "@/lib/types";
import AgentCards from "./AgentCards";
import AuditPanel from "./AuditPanel";
import LiveFeed from "./LiveFeed";
import ScoreDistribution from "./ScoreDistribution";
import StatsCards from "./StatsCards";
import TimelineChart from "./TimelineChart";
import TransactionTable from "./TransactionTable";
import ViolationLog from "./ViolationLog";

type Tab = "overview" | "transactions" | "agents" | "audit";

export default function Dashboard() {
  const [tab, setTab] = useState<Tab>("overview");
  const [stats, setStats] = useState<Stats | null>(null);
  const [transactions, setTransactions] = useState<Transaction[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [violations, setViolations] = useState<Violation[]>([]);
  const [timeline, setTimeline] = useState<TimelineBucket[]>([]);
  const [auditReports, setAuditReports] = useState<AuditReport[]>([]);
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [s, t, a, v, tl, ar] = await Promise.all([
        api.stats(),
        api.transactions({ limit: 100, flagged_only: flaggedOnly }),
        api.agents(),
        api.violations(20),
        api.timeline(24),
        api.auditReports(),
      ]);
      setStats(s);
      setTransactions(t);
      setAgents(a);
      setViolations(v);
      setTimeline(tl);
      setAuditReports(ar);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load data");
    }
  }, [flaggedOnly]);

  useEffect(() => {
    const initial = setTimeout(loadData, 0);
    const interval = setInterval(loadData, 5000);
    return () => {
      clearTimeout(initial);
      clearInterval(interval);
    };
  }, [loadData]);

  const tabs: { key: Tab; label: string }[] = [
    { key: "overview", label: "Overview" },
    { key: "transactions", label: "Transactions" },
    { key: "agents", label: "Agents" },
    { key: "audit", label: "Audit" },
  ];

  return (
    <div className="min-h-screen">
      {/* Header */}
      <header className="border-b border-gray-800 px-6 py-4">
        <div className="max-w-7xl mx-auto flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-lg bg-blue-600 flex items-center justify-center text-white font-bold text-sm">
              PG
            </div>
            <div>
              <h1 className="text-lg font-bold text-white">PayGuard</h1>
              <p className="text-xs text-gray-500">
                AI Agent Payment Security
              </p>
            </div>
          </div>
          <div className="flex items-center gap-6">
            <div className="hidden md:flex items-center gap-3 text-xs text-gray-500">
              <span className="px-2 py-1 rounded bg-gray-800 text-gray-400">Statistical</span>
              <span className="text-gray-600">→</span>
              <span className="px-2 py-1 rounded bg-blue-900/50 text-blue-300">ML (IsolationForest)</span>
              <span className="text-gray-600">→</span>
              <span className="px-2 py-1 rounded bg-purple-900/50 text-purple-300">LLM (Llama 3.1)</span>
            </div>
            <span className="text-xs text-gray-500">
              X402 / Base Sepolia
            </span>
            <div className="flex items-center gap-1.5">
              <div className="w-2 h-2 rounded-full bg-emerald-500 pulse-green" />
              <span className="text-xs text-emerald-400">Active</span>
            </div>
          </div>
        </div>
      </header>

      {/* Tab nav */}
      <nav className="border-b border-gray-800 px-6">
        <div className="max-w-7xl mx-auto flex gap-1">
          {tabs.map((t) => (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              className={`px-4 py-3 text-sm transition-colors border-b-2 ${
                tab === t.key
                  ? "border-blue-500 text-blue-400"
                  : "border-transparent text-gray-400 hover:text-gray-200"
              }`}
            >
              {t.label}
            </button>
          ))}
        </div>
      </nav>

      {/* Error */}
      {error && (
        <div className="max-w-7xl mx-auto px-6 pt-4">
          <div className="bg-red-900/30 border border-red-800 rounded-lg px-4 py-3 text-sm text-red-300">
            {error} — Is the PayGuard server running?
          </div>
        </div>
      )}

      {/* Content */}
      <main className="max-w-7xl mx-auto px-6 py-6 space-y-6">
        {tab === "overview" && (
          <>
            <StatsCards stats={stats} />

            <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
              <div className="lg:col-span-2">
                <h3 className="text-sm font-medium text-gray-300 mb-2">
                  Transaction Volume
                </h3>
                <TimelineChart data={timeline} />
              </div>
              <div>
                <h3 className="text-sm font-medium text-gray-300 mb-2">
                  Live Events
                </h3>
                <LiveFeed />
              </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <div>
                <h3 className="text-sm font-medium text-gray-300 mb-2">
                  Recent Violations
                </h3>
                <ViolationLog violations={violations} />
              </div>
              <div>
                <h3 className="text-sm font-medium text-gray-300 mb-2">
                  Anomaly Score Distribution
                </h3>
                <ScoreDistribution transactions={transactions} />
              </div>
            </div>

            <div>
              <h3 className="text-sm font-medium text-gray-300 mb-2">
                Recent Transactions
              </h3>
              <TransactionTable
                transactions={transactions.slice(0, 20)}
                showAgent
              />
            </div>
          </>
        )}

        {tab === "transactions" && (
          <>
            <div className="flex items-center gap-3">
              <label className="flex items-center gap-2 text-sm text-gray-400 cursor-pointer">
                <input
                  type="checkbox"
                  checked={flaggedOnly}
                  onChange={(e) => setFlaggedOnly(e.target.checked)}
                  className="rounded bg-gray-700 border-gray-600"
                />
                Flagged only
              </label>
              <button
                onClick={loadData}
                className="text-xs text-blue-400 hover:text-blue-300"
              >
                Refresh
              </button>
            </div>
            <TransactionTable transactions={transactions} showAgent />
          </>
        )}

        {tab === "agents" && <AgentCards agents={agents} />}

        {tab === "audit" && <AuditPanel reports={auditReports} onAudit={loadData} />}
      </main>
    </div>
  );
}
