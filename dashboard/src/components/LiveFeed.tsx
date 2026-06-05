"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";

interface LiveEvent {
  id: number;
  timestamp: string;
  decision: string;
  endpoint: string;
  sender: string;
  score: number;
}

export default function LiveFeed() {
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const eventIdRef = useRef(0);

  useEffect(() => {
    const url = api.sseUrl();
    const es = new EventSource(url);

    es.onopen = () => setConnected(true);
    es.onerror = () => setConnected(false);

    es.addEventListener("transaction", (e) => {
      try {
        const data = JSON.parse(e.data);
        const evt: LiveEvent = {
          id: ++eventIdRef.current,
          timestamp: new Date().toLocaleTimeString(),
          decision: data.final_decision || "allow",
          endpoint:
            data.transaction?.endpoint ||
            data.transaction?.method ||
            "unknown",
          sender: data.transaction?.sender || "unknown",
          score: data.anomaly?.score ?? 0,
        };
        setEvents((prev) => [evt, ...prev].slice(0, 50));
      } catch {
        // skip malformed events
      }
    });

    return () => es.close();
  }, []);

  return (
    <div className="card">
      <div className="flex items-center gap-2 mb-3">
        <div
          className={`w-2 h-2 rounded-full ${connected ? "bg-emerald-500 pulse-green" : "bg-red-500"}`}
        />
        <span className="text-xs text-gray-400 uppercase tracking-wider">
          Live Feed {connected ? "" : "(disconnected)"}
        </span>
      </div>

      {!events.length ? (
        <div className="text-xs text-gray-500 text-center py-4">
          Waiting for events...
        </div>
      ) : (
        <div className="space-y-1 max-h-[300px] overflow-y-auto">
          {events.map((evt) => (
            <div
              key={evt.id}
              className={`flex items-center gap-2 text-xs py-1.5 px-2 rounded ${
                evt.decision === "block"
                  ? "bg-red-900/20"
                  : evt.decision === "review"
                    ? "bg-yellow-900/20"
                    : "bg-gray-800/30"
              }`}
            >
              <span className="text-gray-500 w-16 shrink-0">
                {evt.timestamp}
              </span>
              <span
                className={`w-14 text-center font-medium rounded px-1 py-0.5 ${
                  evt.decision === "block"
                    ? "badge-block"
                    : evt.decision === "review"
                      ? "badge-warn"
                      : "badge-allow"
                }`}
              >
                {evt.decision.toUpperCase()}
              </span>
              <span className="text-gray-300 truncate flex-1">
                {evt.endpoint}
              </span>
              <span className="text-gray-500 font-mono shrink-0">
                {evt.score.toFixed(2)}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
