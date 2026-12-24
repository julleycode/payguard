"use client";

import type { Agent } from "@/lib/types";

function StatusDot({ status }: { status: string }) {
  const color =
    status === "active"
      ? "bg-emerald-500 pulse-green"
      : status === "frozen"
        ? "bg-blue-400"
        : "bg-red-500";
  return <div className={`w-2.5 h-2.5 rounded-full ${color}`} />;
}

export default function AgentCards({ agents }: { agents: Agent[] }) {
  if (!agents.length) {
    return (
      <div className="card text-center text-gray-500 py-6">
        No agents registered
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
      {agents.map((agent) => {
        const usage =
          agent.daily_cap > 0
            ? Math.min(100, (agent.spent_today / agent.daily_cap) * 100)
            : 100;
        return (
        <div key={agent.address} className="card">
          <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2">
              <StatusDot status={agent.status} />
              <span className="font-medium text-sm">{agent.name}</span>
            </div>
            <span className="text-xs px-2 py-0.5 rounded bg-gray-700 text-gray-300 uppercase">
              {agent.status}
            </span>
          </div>

          <div className="font-mono text-xs text-gray-500 mb-3 truncate">
            {agent.address}
          </div>

          <div className="grid grid-cols-2 gap-2 text-xs">
            <div>
              <div className="text-gray-500">Transactions</div>
              <div className="font-medium">{agent.total_transactions}</div>
            </div>
            <div>
              <div className="text-gray-500">Total Spent</div>
              <div className="font-medium text-emerald-400">
                ${agent.total_spent.toFixed(4)}
              </div>
            </div>
            <div>
              <div className="text-gray-500">Daily Cap</div>
              <div className="font-medium">${agent.daily_cap}</div>
            </div>
            <div>
              <div className="text-gray-500">Max/TX</div>
              <div className="font-medium">${agent.max_per_tx}</div>
            </div>
          </div>

          <div className="mt-3">
            <div className="flex justify-between text-xs text-gray-500 mb-1">
              <span>Daily usage</span>
              <span>
                {usage.toFixed(0)}%
              </span>
            </div>
            <div className="score-bar">
              <div
                className="score-bar-fill bg-blue-500"
                style={{
                  width: `${usage}%`,
                }}
              />
            </div>
          </div>
        </div>
        );
      })}
    </div>
  );
}
