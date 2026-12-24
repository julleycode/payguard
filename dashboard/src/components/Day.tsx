"use client";

import { useState } from "react";
import { clock } from "@/lib/text";
import type { TimelineBucket } from "@/lib/types";

const HALF_HOUR = 30 * 60 * 1000;

/** Payments per half hour: what went through above the line, what was stopped below it. */
export default function Day({ data }: { data: TimelineBucket[] }) {
  const [at, setAt] = useState<number | null>(null);
  const found = new Map(data.map((d) => [new Date(d.timestamp).getTime(), d]));
  const last = Math.max(0, ...found.keys());
  if (!last) return null;
  const slots = Array.from({ length: 48 }, (_, i) => {
    const time = last - (47 - i) * HALF_HOUR;
    const d = found.get(time);
    return { time, passed: d?.passed ?? 0, blocked: d?.blocked ?? 0 };
  });
  const top = Math.max(1, ...slots.map((s) => s.passed));
  const bottom = Math.max(1, ...slots.map((s) => s.blocked));
  const unit = 120 / (top + bottom);
  const height = (n: number) => (n ? Math.max(3, n * unit) : 0);
  const picked = at === null ? null : slots[at];
  const iso = (t: number) => new Date(t).toISOString();

  return (
    <section aria-labelledby="day" className="bg-sheet px-4 py-4 sm:px-6">
      <h2 id="day" className="wide text-xl font-bold">
        Last 24 hours
      </h2>
      <p className="num mt-1 h-5 text-[13px] text-soft">
        {picked
          ? `${clock(iso(picked.time))} to ${clock(iso(picked.time + HALF_HOUR))}: ${picked.passed} went through, ${picked.blocked} stopped`
          : "Payments per half hour"}
      </p>
      <div className="mt-3 flex" onMouseLeave={() => setAt(null)} aria-hidden>
        {slots.map((s, i) => (
          <span
            key={s.time}
            onMouseEnter={() => setAt(i)}
            onClick={() => setAt(i)}
            className={`flex-1 px-px ${at === i ? "bg-paper" : ""}`}
          >
            <span className="flex flex-col justify-end" style={{ height: top * unit }}>
              <span className="rounded-t-[3px] bg-pass" style={{ height: height(s.passed) }} />
            </span>
            <span className="-mx-px block h-0.5 bg-ink" />
            <span className="block" style={{ height: bottom * unit }}>
              <span
                className="block rounded-b-[3px] bg-stop"
                style={{ height: height(s.blocked) }}
              />
            </span>
          </span>
        ))}
      </div>
      <div className="num mt-1 flex justify-between text-[13px] text-soft" aria-hidden>
        <span>{clock(iso(slots[0].time))}</span>
        <span>{clock(iso(slots[24].time))}</span>
        <span>{clock(iso(slots[47].time))}</span>
      </div>
      <ul className="mt-3 flex gap-5 text-[13px]">
        <li className="flex items-center gap-2">
          <span className="h-3 w-3 bg-pass" /> Went through, above the line
        </li>
        <li className="flex items-center gap-2">
          <span className="h-3 w-3 bg-stop" /> Stopped, below
        </li>
      </ul>
      <details className="mt-3 text-[13px]">
        <summary className="cursor-pointer text-soft">Show as a table</summary>
        <table className="num mt-2 w-full text-left">
          <thead>
            <tr className="text-soft">
              <th className="font-normal">From</th>
              <th className="font-normal">Went through</th>
              <th className="font-normal">Stopped</th>
            </tr>
          </thead>
          <tbody>
            {slots
              .filter((s) => s.passed || s.blocked)
              .map((s) => (
                <tr key={s.time} className="border-t border-rule">
                  <td>{clock(iso(s.time))}</td>
                  <td>{s.passed}</td>
                  <td>{s.blocked}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </details>
    </section>
  );
}
