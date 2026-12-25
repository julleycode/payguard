"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { money, networkName, short } from "@/lib/text";
import type { Agent, Demo, Stats, Status, TimelineBucket, Transaction, Waiting } from "@/lib/types";
import Agents from "./Agents";
import Attacks from "./Attacks";
import Day from "./Day";
import Gate from "./Gate";
import Proof from "./Proof";

const TABS = { gate: "Payments", agents: "Agents", proof: "Proof" };
type Tab = keyof typeof TABS;

interface Data {
  stats: Stats;
  status: Status;
  transactions: Transaction[];
  agents: Agent[];
  waiting: Waiting[];
  timeline: TimelineBucket[];
}

async function load(): Promise<Data> {
  const [stats, status, transactions, agents, waiting, timeline] = await Promise.all([
    api.stats(),
    api.status(),
    api.transactions(),
    api.agents(),
    api.waiting(),
    api.timeline(),
  ]);
  return { stats, status, transactions, agents, waiting, timeline };
}

function StopButton({ stopped, onChange }: { stopped: boolean; onChange: () => Promise<void> }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState(false);
  async function set(value: boolean) {
    try {
      await api.stop(value);
      setError(false);
      dialog.current?.close();
      await onChange();
    } catch {
      setError(true);
    }
  }
  if (stopped)
    return (
      <button className="button bg-sheet text-ink hover:bg-paper" onClick={() => set(false)}>
        {error ? "Try again to allow payments" : "Allow payments again"}
      </button>
    );
  return (
    <>
      <button
        className="cursor-pointer border-2 border-stop px-3.5 py-1.5 font-bold text-stop hover:bg-stop hover:text-sheet"
        onClick={() => dialog.current?.showModal()}
      >
        Stop all payments
      </button>
      <dialog
        ref={dialog}
        aria-labelledby="stop-title"
        className="m-auto w-[min(28rem,calc(100vw-2rem))] bg-sheet p-6 text-ink"
      >
        <h2 id="stop-title" className="wide text-xl font-bold">
          Stop all payments?
        </h2>
        <p className="mt-2">
          Every agent is refused until you allow payments again. Payments already on their way
          cannot be called back.
        </p>
        {error && <p className="mt-2 text-stop">That did not work. Try again.</p>}
        <div className="mt-5 flex gap-2">
          <button className="button bg-stop hover:bg-stop/85" onClick={() => set(true)}>
            Stop all payments
          </button>
          <button className="button-plain" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
        </div>
      </dialog>
    </>
  );
}

export default function Dashboard({ demoMode }: { demoMode: boolean }) {
  const [tab, setTab] = useState<Tab>("gate");
  const [data, setData] = useState<Data | null>(null);
  const [demo, setDemo] = useState<Demo | null>(null);
  const [seenUpTo, setSeenUpTo] = useState(Infinity);
  const [error, setError] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [next, demoInfo] = await Promise.all([load(), demoMode ? api.demo() : null]);
      setData(next);
      setDemo(demoInfo);
      // Only what arrives after the first load is animated
      setSeenUpTo((old) =>
        old === Infinity ? Math.max(0, ...next.transactions.map((t) => t.id)) : old,
      );
      setError(false);
    } catch {
      setError(true);
    }
  }, [demoMode]);

  useEffect(() => {
    let soon = setTimeout(refresh, 0);
    const interval = setInterval(refresh, 5000);
    const stream = new EventSource("/dashboard/stream");
    // The event comes just before the decision is stored
    stream.addEventListener("transaction", () => {
      clearTimeout(soon);
      soon = setTimeout(refresh, 250);
    });
    return () => {
      clearTimeout(soon);
      clearInterval(interval);
      stream.close();
    };
  }, [refresh]);

  const names = useMemo(() => {
    const found = new Map<string, string>();
    for (const [a, n] of Object.entries(demo?.names ?? {})) found.set(a.toLowerCase(), n);
    for (const a of data?.agents ?? []) if (a.name) found.set(a.address.toLowerCase(), a.name);
    return found;
  }, [data?.agents, demo?.names]);
  const name = useCallback(
    (address: string) => names.get(address.toLowerCase()) ?? short(address),
    [names],
  );

  async function answer(id: string, approve: boolean) {
    await api.answer(id, approve).catch(() => {}); // answered elsewhere: the reload shows it
    await refresh();
  }

  const status = data?.status;
  const watcher = status?.watcher;
  const stopped = status?.stopped ?? false;

  return (
    <div className="mx-auto max-w-[1360px] px-3 pb-16 sm:px-6">
      <header
        className={`-mx-3 flex flex-wrap items-center gap-x-8 gap-y-3 px-3 py-4 sm:-mx-6 sm:px-6 ${stopped ? "bg-stop text-sheet" : ""}`}
      >
        <h1 className="wide text-2xl font-extrabold tracking-tight">PayGuard</h1>
        <nav className="flex gap-5" aria-label="Main">
          {(Object.keys(TABS) as Tab[]).map((t) => (
            <button
              key={t}
              aria-current={tab === t ? "page" : undefined}
              onClick={() => {
                setTab(t);
                setSeenUpTo(Math.max(0, ...(data?.transactions ?? []).map((tx) => tx.id)));
              }}
              className="cursor-pointer border-b-[3px] border-transparent py-1 aria-[current=page]:border-current aria-[current=page]:font-bold"
            >
              {TABS[t]}
            </button>
          ))}
        </nav>
        <div className="ml-auto flex flex-wrap items-center gap-4">
          {status && (
            <span>
              {demo ? "Local copy of Base, no real money" : networkName(status.network)}
              {status.testnet_mode && ", payments are simulated"}
            </span>
          )}
          {status && <StopButton stopped={stopped} onChange={refresh} />}
        </div>
      </header>

      {error && (
        <p role="alert" className="mb-4 bg-ink px-4 py-3 text-sheet sm:px-6">
          {data
            ? "The connection to PayGuard is lost, so this page is out of date. Trying again."
            : "PayGuard does not answer. Check that the server runs and that PAYGUARD_API_URL points to it."}
        </p>
      )}
      {watcher?.error && (
        <p role="alert" className="mb-4 bg-hold px-4 py-3 sm:px-6">
          Payments that go around PayGuard are not being noticed right now: {watcher.error}. If this
          stays, set PAYMENT_RPC_URL to a node that allows eth_getLogs.
        </p>
      )}

      <main>
        {data && tab === "gate" && (
          <>
            <p className="wide num max-w-[22ch] py-8 text-[clamp(2rem,5.4vw,4.25rem)] font-extrabold leading-[1.02] tracking-[-0.02em] sm:py-12">
              {stopped
                ? "All payments are stopped."
                : `${money(data.stats.total_volume_usd)} went through today. ${money(data.stats.blocked_volume_usd)} was stopped.`}
            </p>
            <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_380px]">
              <Gate
                transactions={data.transactions}
                waiting={data.waiting}
                agents={data.agents.map((a) => a.address)}
                name={name}
                seenUpTo={seenUpTo}
                onAnswer={answer}
              />
              <div className="grid gap-6 md:grid-cols-2 xl:grid-cols-1">
                {demo && <Attacks demo={demo} onDone={refresh} />}
                <Day data={data.timeline} />
              </div>
            </div>
          </>
        )}
        {data && tab === "agents" && (
          <Agents
            agents={data.agents}
            canCreate={data.status.wallets_enabled}
            onChange={refresh}
          />
        )}
        {data && tab === "proof" && <Proof agents={data.agents} name={name} />}
        {!data && !error && <p className="py-12 text-soft">Loading payments</p>}
      </main>
    </div>
  );
}
