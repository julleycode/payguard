"use client";

import type { Stats } from "@/lib/types";

function StatCard({
  label,
  value,
  sub,
  color,
}: {
  label: string;
  value: string | number;
  sub?: string;
  color: string;
}) {
  return (
    <div className="card">
      <div className="text-xs uppercase tracking-wider text-gray-400 mb-1">
        {label}
      </div>
      <div className={`text-2xl font-bold ${color}`}>{value}</div>
      {sub && <div className="text-xs text-gray-500 mt-1">{sub}</div>}
    </div>
  );
}

export default function StatsCards({ stats }: { stats: Stats | null }) {
  if (!stats) {
    return (
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {Array.from({ length: 5 }).map((_, i) => (
          <div key={i} className="card animate-pulse h-20" />
        ))}
      </div>
    );
  }

  return (
    <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
      <StatCard
        label="Transactions"
        value={stats.total_transactions.toLocaleString()}
        color="text-blue-400"
      />
      <StatCard
        label="Volume"
        value={`$${stats.total_volume_usd.toFixed(2)}`}
        color="text-emerald-400"
      />
      <StatCard
        label="Blocked"
        value={stats.blocked_transactions}
        color="text-red-400"
      />
      <StatCard
        label="Flagged"
        value={stats.flagged_transactions}
        color="text-yellow-400"
      />
      <StatCard
        label="Violations"
        value={stats.total_violations}
        color="text-orange-400"
      />
    </div>
  );
}
