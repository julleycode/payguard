"use client";

import { useState } from "react";
import { clock, kind, mainReason, money, named, outcome, reasons, type Outcome } from "@/lib/text";
import type { Transaction, Waiting } from "@/lib/types";

type Name = (address: string) => string;
type Filter = "all" | "stopped" | "agent";

const LINE: Record<Outcome, string> = {
  passed: "bg-pass",
  sending: "bg-pass",
  stopped: "bg-stop",
  held: "bg-hold",
  released: "bg-soft/40",
  outside: "bg-stop",
};
const POST: Record<Outcome, string> = {
  passed: "post-open",
  sending: "post-open",
  stopped: "post-stop",
  held: "post-hold",
  released: "",
  outside: "",
};

function Before({ who, usd, line }: { who: string; usd: number; line: string }) {
  return (
    <div className="flex min-w-0 items-center gap-2 pl-4 sm:gap-3 sm:pl-6">
      <span className="flex min-w-0 flex-col sm:contents">
        <span className="truncate font-semibold">{who}</span>
        <span className="num sm:order-2">{money(usd)}</span>
      </span>
      <span className={`line sm:order-1 ${line}`} />
      <span className={`line hidden sm:order-3 sm:block sm:flex-none sm:basis-6 ${line}`} />
    </div>
  );
}

/** Money that went around the wall instead of through it. */
function Detour() {
  return (
    <svg
      viewBox="0 0 28 52"
      preserveAspectRatio="none"
      className="absolute inset-0 h-full w-full"
      aria-hidden
    >
      <path d="M0 26H3V6H25V26H28" fill="none" stroke="#F7FAF9" strokeWidth="9" />
      <path d="M0 26H3V6H25V26H28" fill="none" stroke="#C4203B" strokeWidth="3" />
    </svg>
  );
}

function Row({ tx, name, fresh }: { tx: Transaction; name: Name; fresh: boolean }) {
  const [open, setOpen] = useState(false);
  const what = outcome(tx);
  const through = what === "passed" || what === "sending" || what === "outside";
  const note = {
    passed: kind(tx),
    sending: `${kind(tx)}, not confirmed yet`,
    outside: "Went around PayGuard",
    stopped: `To ${name(tx.receiver)}`,
    held: `To ${name(tx.receiver)}`,
    released: "Nothing was paid",
  }[what];

  return (
    <li className={fresh ? "arrive" : ""}>
      <button
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="gate-row w-full cursor-pointer text-left hover:bg-paper/40"
      >
        <Before who={name(tx.sender)} usd={tx.amount_usd} line={LINE[what]} />
        <span className={`post ${POST[what]}`}>{what === "outside" && <Detour />}</span>
        <span className="after flex min-w-0 items-center gap-3 pr-4 sm:pr-6">
          {through && <span className={`line max-w-24 ${LINE[what]}`} />}
          <span className={`min-w-0 flex-auto py-2 leading-tight ${through ? "" : "pl-2"}`}>
            <span
              className={`block sm:truncate ${what === "stopped" || what === "outside" ? "font-semibold text-stop" : ""}`}
            >
              {what === "stopped"
                ? mainReason(tx.policy_reason)
                : what === "held"
                  ? "Held for a person to decide"
                  : what === "released"
                    ? "Did not go through"
                    : name(tx.receiver)}
            </span>
            <span className="block truncate text-[13px] text-soft">{note}</span>
          </span>
          <time className="num hidden text-[13px] text-soft sm:block" dateTime={tx.timestamp}>
            {clock(tx.timestamp)}
          </time>
        </span>
      </button>
      {open && (
        <div className="gate-row">
          <dl className="col-start-3 space-y-2 pb-4 pl-2 pr-4 text-[13px] sm:pr-6">
            <Fact label="Decision">
              {reasons(tx.policy_reason).map((r, i) => (
                <p key={i}>{named(r.detail, name)}</p>
              ))}
            </Fact>
            <Fact label="Asked for">{tx.endpoint}</Fact>
            <Fact label="Recipient">{tx.receiver}</Fact>
            {tx.anomaly_score !== null && (
              <Fact label="How unusual">{Math.round(tx.anomaly_score * 100)} out of 100</Fact>
            )}
            {tx.tx_hash && <Fact label="Transaction">{tx.tx_hash}</Fact>}
          </dl>
          <span className="post col-start-2 row-start-1" />
        </div>
      )}
    </li>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-soft">{label}</dt>
      <dd className="break-words">{children}</dd>
    </div>
  );
}

function WaitingRow({
  item,
  name,
  onAnswer,
}: {
  item: Waiting;
  name: Name;
  onAnswer: (id: string, approve: boolean) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const answer = async (approve: boolean) => {
    setBusy(true);
    await onAnswer(item.id, approve);
    setBusy(false);
  };
  return (
    <li className="gate-row bg-hold/25">
      <Before who={name(item.address)} usd={item.amount_usd} line="bg-hold" />
      <span className="post post-hold" />
      <span className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 py-3 pl-2 pr-4 sm:pr-6">
        <span className="min-w-0 flex-auto leading-tight">
          <span className="block font-semibold">Pay {name(item.receiver)}?</span>
          <span className="block text-[13px] text-soft">Asked at {clock(item.created_at)}</span>
        </span>
        <span className="flex gap-2">
          <button className="button" disabled={busy} onClick={() => answer(true)}>
            Approve
          </button>
          <button className="button-plain" disabled={busy} onClick={() => answer(false)}>
            Refuse
          </button>
        </span>
      </span>
    </li>
  );
}

export default function Gate({
  transactions,
  waiting,
  name,
  agents,
  seenUpTo,
  onAnswer,
}: {
  transactions: Transaction[];
  waiting: Waiting[];
  name: Name;
  agents: string[];
  seenUpTo: number;
  onAnswer: (id: string, approve: boolean) => Promise<void>;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const [agent, setAgent] = useState("");
  const [count, setCount] = useState(18);

  // Payments that still wait are already listed on top, with their buttons
  const pending = new Set(waiting.map((w) => `${w.address} ${w.receiver} ${w.amount_usd}`));
  const shown = transactions.filter(
    (tx) =>
      !(tx.status === "held" && pending.has(`${tx.sender} ${tx.receiver} ${tx.amount_usd}`)) &&
      (filter !== "stopped" || ["stopped", "outside"].includes(outcome(tx))) &&
      (!agent || tx.sender === agent),
  );

  return (
    <section aria-labelledby="gate" className="bg-sheet">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-3 px-4 py-4 sm:px-6">
        <h2 id="gate" className="wide mr-auto text-xl font-bold">
          At the gate
        </h2>
        <div className="flex" role="group" aria-label="Which payments to show">
          {(["all", "stopped"] as const).map((f) => (
            <button
              key={f}
              aria-pressed={filter === f}
              onClick={() => setFilter(f)}
              className="cursor-pointer border border-ink/35 px-3 py-1.5 first:border-r-0 aria-pressed:border-ink aria-pressed:bg-ink aria-pressed:text-sheet"
            >
              {f === "all" ? "All payments" : "Stopped"}
            </button>
          ))}
        </div>
        <select
          aria-label="Agent"
          value={agent}
          onChange={(e) => setAgent(e.target.value)}
          className="border border-ink/35 bg-sheet px-2 py-1.5"
        >
          <option value="">Every agent</option>
          {agents.map((a) => (
            <option key={a} value={a}>
              {name(a)}
            </option>
          ))}
        </select>
      </div>
      <ul>
        {waiting.map((item) => (
          <WaitingRow key={item.id} item={item} name={name} onAnswer={onAnswer} />
        ))}
        {shown.slice(0, count).map((tx) => (
          <Row key={tx.id} tx={tx} name={name} fresh={tx.id > seenUpTo} />
        ))}
        {!shown.length && !waiting.length && (
          <li className="gate-row">
            <span className="flex items-center pl-4 text-soft sm:pl-6">Nothing yet</span>
            <span className="post" />
            <span className="self-center py-4 pl-3 pr-4 text-soft">
              {filter === "stopped"
                ? "No payment has been stopped."
                : "Payments appear here as soon as an agent asks to make one."}
            </span>
          </li>
        )}
      </ul>
      {shown.length > count && (
        <button
          onClick={() => setCount(count + 30)}
          className="w-full cursor-pointer border-t border-rule px-6 py-3 font-semibold hover:bg-paper/40"
        >
          Show older payments
        </button>
      )}
    </section>
  );
}
