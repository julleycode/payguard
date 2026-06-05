"use client";

import type { Transaction } from "@/lib/types";

function shortenAddress(addr: string): string {
  if (addr.length <= 14) return addr;
  return `${addr.slice(0, 8)}...${addr.slice(-4)}`;
}

function DecisionBadge({ decision }: { decision: string | null }) {
  if (!decision) return <span className="text-gray-500 text-xs">--</span>;
  const cls =
    decision === "block"
      ? "badge-block"
      : decision === "warn"
        ? "badge-warn"
        : decision === "allow"
          ? "badge-allow"
          : "badge-review";
  return (
    <span className={`${cls} px-2 py-0.5 rounded text-xs font-medium`}>
      {decision.toUpperCase()}
    </span>
  );
}

function ScoreBar({ score }: { score: number | null }) {
  if (score === null || score === undefined)
    return <span className="text-gray-500 text-xs">--</span>;

  const pct = Math.min(100, Math.round(score * 100));
  const color =
    score >= 0.8
      ? "bg-red-500"
      : score >= 0.5
        ? "bg-yellow-500"
        : score >= 0.3
          ? "bg-blue-400"
          : "bg-emerald-500";

  return (
    <div className="flex items-center gap-2 min-w-[100px]">
      <div className="score-bar flex-1">
        <div className={`score-bar-fill ${color}`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs text-gray-400 w-8 text-right">{score.toFixed(2)}</span>
    </div>
  );
}

export default function TransactionTable({
  transactions,
  showAgent,
}: {
  transactions: Transaction[];
  showAgent?: boolean;
}) {
  if (!transactions.length) {
    return (
      <div className="card text-center text-gray-500 py-8">
        No transactions yet
      </div>
    );
  }

  return (
    <div className="card overflow-x-auto p-0">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-gray-700/50 text-xs text-gray-400 uppercase tracking-wider">
            <th className="text-left p-3">Time</th>
            {showAgent && <th className="text-left p-3">Agent</th>}
            <th className="text-left p-3">Endpoint</th>
            <th className="text-right p-3">Amount</th>
            <th className="text-center p-3">Decision</th>
            <th className="text-left p-3">Anomaly</th>
          </tr>
        </thead>
        <tbody>
          {transactions.map((tx) => (
            <tr
              key={tx.id}
              className={`border-b border-gray-800/50 hover:bg-gray-800/30 transition-colors ${
                tx.flagged ? "bg-red-900/10" : ""
              }`}
            >
              <td className="p-3 text-xs text-gray-400 whitespace-nowrap">
                {tx.timestamp
                  ? new Date(tx.timestamp).toLocaleTimeString()
                  : "--"}
              </td>
              {showAgent && (
                <td className="p-3 font-mono text-xs text-blue-300">
                  {shortenAddress(tx.sender)}
                </td>
              )}
              <td className="p-3">
                <span className="text-xs text-gray-300">{tx.method}</span>{" "}
                <span className="text-gray-400 text-xs">
                  {tx.endpoint.replace(tx.method + " ", "")}
                </span>
              </td>
              <td className="p-3 text-right font-mono text-xs">
                ${tx.amount_usd.toFixed(4)}
              </td>
              <td className="p-3 text-center">
                <DecisionBadge decision={tx.policy_decision} />
              </td>
              <td className="p-3">
                <ScoreBar score={tx.anomaly_score} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
