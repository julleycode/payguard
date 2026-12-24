"use client";

import { useState } from "react";
import { api } from "@/lib/api";
import { money } from "@/lib/text";
import type { Demo } from "@/lib/types";

/** Only in the local demo (scripts/demo.py): lets a visitor attack the agents. */
export default function Attacks({ demo, onDone }: { demo: Demo; onDone: () => Promise<void> }) {
  const [running, setRunning] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function run(id: string) {
    setRunning(id);
    setError(null);
    try {
      await api.attack(id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The attack could not be started");
    }
    await onDone();
    setRunning(null);
  }

  return (
    <section aria-labelledby="attacks" className="bg-ink px-4 py-5 text-sheet sm:px-6">
      <h2 id="attacks" className="wide text-xl font-bold">
        Attack these agents
      </h2>
      <p className="mt-1 text-sheet/80">
        Pick one and watch the gate. The attacker’s wallet holds{" "}
        <strong className="num">{money(demo.thief_balance)}</strong>.
      </p>
      <ul className="mt-3">
        {demo.attacks.map((a) => (
          <li key={a.id} className="border-t border-sheet/25">
            <button
              onClick={() => run(a.id)}
              disabled={running !== null}
              className="w-full cursor-pointer py-2.5 text-left hover:underline disabled:cursor-default disabled:no-underline disabled:opacity-60 disabled:aria-busy:opacity-100 focus-visible:outline-hold"
              aria-busy={running === a.id}
            >
              <span className="block font-semibold">
                {running === a.id ? "Attacking now" : a.title}
              </span>
              <span className="block text-[13px] text-sheet/75">{a.detail}</span>
            </button>
          </li>
        ))}
      </ul>
      {error && (
        <p role="alert" className="mt-2 text-hold">
          {error}
        </p>
      )}
    </section>
  );
}
