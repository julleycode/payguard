"use client";

import type { Transaction } from "@/lib/types";

export default function ScoreDistribution({
  transactions,
}: {
  transactions: Transaction[];
}) {
  const scored = transactions.filter(
    (t) => t.anomaly_score !== null && t.anomaly_score !== undefined
  );

  if (!scored.length) {
    return (
      <div className="card text-center text-gray-500 py-6 text-sm">
        No scored transactions
      </div>
    );
  }

  const buckets = [
    { label: "0-0.2", color: "bg-emerald-500", min: 0, max: 0.2, count: 0 },
    { label: "0.2-0.4", color: "bg-blue-500", min: 0.2, max: 0.4, count: 0 },
    { label: "0.4-0.6", color: "bg-yellow-500", min: 0.4, max: 0.6, count: 0 },
    { label: "0.6-0.8", color: "bg-orange-500", min: 0.6, max: 0.8, count: 0 },
    { label: "0.8-1.0", color: "bg-red-500", min: 0.8, max: 1.0, count: 0 },
  ];

  for (const t of scored) {
    const s = t.anomaly_score!;
    for (const b of buckets) {
      if (s >= b.min && s < b.max) {
        b.count++;
        break;
      }
      if (s >= 1.0 && b.max === 1.0) {
        b.count++;
        break;
      }
    }
  }

  const maxCount = Math.max(...buckets.map((b) => b.count), 1);

  return (
    <div className="card">
      <div className="space-y-2">
        {buckets.map((b) => (
          <div key={b.label} className="flex items-center gap-3 text-xs">
            <span className="w-10 text-gray-500 text-right">{b.label}</span>
            <div className="flex-1 h-5 bg-gray-800 rounded overflow-hidden">
              <div
                className={`h-full ${b.color} rounded transition-all duration-500`}
                style={{ width: `${(b.count / maxCount) * 100}%` }}
              />
            </div>
            <span className="w-8 text-gray-400 text-right">{b.count}</span>
          </div>
        ))}
      </div>
      <div className="flex justify-between text-xs text-gray-500 mt-2 pt-2 border-t border-gray-800">
        <span>Normal</span>
        <span>Anomalous</span>
      </div>
    </div>
  );
}
