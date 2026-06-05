"use client";

import type { Violation } from "@/lib/types";

function SeverityIcon({ severity }: { severity: string }) {
  if (severity === "critical")
    return <span className="text-red-500 text-sm">&#x25CF;</span>;
  if (severity === "warning")
    return <span className="text-yellow-500 text-sm">&#x25CF;</span>;
  return <span className="text-blue-400 text-sm">&#x25CF;</span>;
}

export default function ViolationLog({
  violations,
}: {
  violations: Violation[];
}) {
  if (!violations.length) {
    return (
      <div className="card text-center text-gray-500 py-6">
        No violations recorded
      </div>
    );
  }

  return (
    <div className="card p-0">
      <div className="divide-y divide-gray-800/50">
        {violations.slice(0, 15).map((v) => (
          <div
            key={v.id}
            className="flex items-start gap-3 px-4 py-3 hover:bg-gray-800/20"
          >
            <SeverityIcon severity={v.severity} />
            <div className="flex-1 min-w-0">
              <div className="flex items-center gap-2 mb-0.5">
                <span className="text-xs font-medium text-gray-200">
                  {v.rule_name}
                </span>
                <span
                  className={`text-xs px-1.5 py-0.5 rounded ${
                    v.severity === "critical"
                      ? "bg-red-900/50 text-red-300"
                      : v.severity === "warning"
                        ? "bg-yellow-900/50 text-yellow-300"
                        : "bg-blue-900/50 text-blue-300"
                  }`}
                >
                  {v.severity}
                </span>
              </div>
              <div className="text-xs text-gray-400 truncate">
                {v.description}
              </div>
            </div>
            <div className="text-xs text-gray-500 whitespace-nowrap">
              {v.timestamp
                ? new Date(v.timestamp).toLocaleTimeString()
                : "--"}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
