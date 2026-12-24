"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import type { AuditReport } from "@/lib/types";

function RiskBadge({ level }: { level: string }) {
  const cls =
    level === "critical"
      ? "bg-red-900/50 text-red-300"
      : level === "high"
        ? "bg-orange-900/50 text-orange-300"
        : level === "medium"
          ? "bg-yellow-900/50 text-yellow-300"
          : "bg-emerald-900/50 text-emerald-300";
  return (
    <span className={`${cls} px-2 py-0.5 rounded text-xs font-medium uppercase`}>
      {level}
    </span>
  );
}

export default function AuditPanel({
  reports,
  onAudit,
}: {
  reports: AuditReport[];
  onAudit: () => Promise<void>;
}) {
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);

  async function runAudit() {
    setRunning(true);
    setError(null);
    try {
      await api.runAudit(24);
      await onAudit();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Audit failed");
    }
    setRunning(false);
  }

  return (
    <div>
      <div className="flex items-center justify-between mb-3">
        <h3 className="text-sm font-medium text-gray-300">Audit Reports</h3>
        <button
          onClick={runAudit}
          disabled={running}
          className="px-3 py-1.5 text-xs rounded bg-blue-600 hover:bg-blue-500 disabled:opacity-50 transition-colors"
        >
          {running ? "Running..." : "Run Audit"}
        </button>
      </div>

      {error && <p className="mb-3 text-xs text-red-300">{error}</p>}

      {!reports.length ? (
        <div className="card text-center text-gray-500 py-6 text-sm">
          No audit reports yet. Run an audit to generate one.
        </div>
      ) : (
        <div className="space-y-2">
          {reports.map((r) => (
            <div key={r.id} className="card">
              <div
                className="flex items-center justify-between cursor-pointer"
                onClick={() => setExpanded(expanded === r.id ? null : r.id)}
              >
                <div className="flex items-center gap-3">
                  <RiskBadge level={r.risk_level} />
                  <span className="text-sm text-gray-300">
                    {r.report_type === "agent_audit"
                      ? `Agent: ${r.agent_address?.slice(0, 10)}...`
                      : "System Audit"}
                  </span>
                </div>
                <div className="flex items-center gap-3 text-xs text-gray-500">
                  <span>{r.total_transactions} tx</span>
                  <span>
                    {r.timestamp
                      ? new Date(r.timestamp).toLocaleString()
                      : "--"}
                  </span>
                  <span>{expanded === r.id ? "▲" : "▼"}</span>
                </div>
              </div>

              {expanded === r.id && (
                <div className="mt-3 pt-3 border-t border-gray-700/50">
                  <p className="text-sm text-gray-300 mb-3">{r.summary}</p>

                  <div className="grid grid-cols-3 gap-3 mb-3 text-xs">
                    <div>
                      <span className="text-gray-500">Flagged</span>
                      <div className="font-medium text-yellow-400">
                        {r.flagged_count}
                      </div>
                    </div>
                    <div>
                      <span className="text-gray-500">Blocked</span>
                      <div className="font-medium text-red-400">
                        {r.blocked_count}
                      </div>
                    </div>
                    <div>
                      <span className="text-gray-500">Compliance</span>
                      <div className="font-medium text-blue-400">
                        {String(
                          (r.llm_analysis as Record<string, unknown>)
                            ?.compliance_score ?? "--"
                        )}
                        /100
                      </div>
                    </div>
                  </div>

                  {r.recommendations.length > 0 && (
                    <div>
                      <div className="text-xs text-gray-500 mb-1 uppercase tracking-wider">
                        Recommendations
                      </div>
                      <ul className="text-xs text-gray-400 space-y-1">
                        {r.recommendations.map((rec, i) => (
                          <li key={i} className="flex items-start gap-2">
                            <span className="text-blue-400 mt-0.5">→</span>
                            {rec}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
