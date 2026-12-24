"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { money, named, reasons, short } from "@/lib/text";
import type { Agent, AuditReport, ReceiptCheck, ReceiptExport } from "@/lib/types";

const DECISION: Record<string, [string, string]> = {
  allow: ["Allowed", "border-pass"],
  warn: ["Allowed, but unusual", "border-pass"],
  block: ["Stopped", "border-stop"],
  hold: ["Held for a person", "border-hold"],
};

function Receipts({ agent, name }: { agent: Agent; name: (a: string) => string }) {
  const [data, setData] = useState<ReceiptExport | null>(null);
  const [check, setCheck] = useState<ReceiptCheck | null>(null);
  const [error, setError] = useState(false);
  const [count, setCount] = useState(8);

  useEffect(() => {
    let current = true;
    Promise.all([api.receipts(agent.address), api.checkReceipts(agent.address)]).then(
      ([d, c]) => {
        if (!current) return;
        setData(d);
        setCheck(c);
      },
      () => current && setError(true),
    );
    return () => {
      current = false;
    };
  }, [agent.address]);

  if (error) return <p className="text-stop">The receipts could not be loaded. Try again.</p>;
  if (!data || !check) return <p className="text-soft">Checking every signature</p>;
  if (!data.receipts.length)
    return <p className="text-soft">This agent has not asked for a payment yet.</p>;

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-4">
        <p className={`text-lg font-bold ${check.valid ? "" : "text-stop"}`}>
          {check.valid
            ? check.receipts === 1
              ? "The receipt is genuine."
              : `All ${check.receipts} receipts are genuine and in unbroken order.`
            : `Receipt ${check.at} is not genuine. ${check.problem}.`}
        </p>
        <a
          className="button-plain"
          href={`/dashboard/receipts/${agent.address}`}
          download={`receipts-${agent.address}.json`}
        >
          Download receipts
        </a>
      </div>
      <ol className="mt-5">
        {data.receipts
          .slice(-count)
          .reverse()
          .map((r) => {
            const b = JSON.parse(r.body);
            const [label, border] = DECISION[b.decision] ?? [b.decision, "border-ink"];
            return (
              <li key={r.hash} className={`border-l-[6px] pb-5 pl-4 ${border}`}>
                <p className="num">
                  <strong>{label}</strong>: {money(b.amount_usd)} to {name(b.receiver)}
                </p>
                <p className="text-soft">
                  {reasons(b.reason)
                    .map((x) => named(x.detail, name))
                    .join(". ")}
                </p>
                <details className="text-[13px]">
                  <summary className="cursor-pointer text-soft">
                    Receipt {b.seq}, sealed {r.hash.slice(0, 10)}, rules {b.policy.slice(0, 6)}
                  </summary>
                  <pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap break-all bg-paper/60 p-3">
                    {JSON.stringify(b, null, 2)}
                    {"\n\nRules in force\n"}
                    {JSON.stringify(JSON.parse(data.policies[b.policy] ?? "null"), null, 2)}
                    {`\n\nSignature\n${r.signature}`}
                  </pre>
                </details>
              </li>
            );
          })}
      </ol>
      {data.receipts.length > count && (
        <button className="button-plain" onClick={() => setCount(count + 30)}>
          Show older receipts
        </button>
      )}
    </>
  );
}

function Audit() {
  const [reports, setReports] = useState<AuditReport[]>([]);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    api.auditReports().then(setReports, () => setError(true));
  }, []);

  async function run() {
    setRunning(true);
    setError(false);
    try {
      await api.runAudit();
      setReports(await api.auditReports());
    } catch {
      setError(true);
    }
    setRunning(false);
  }

  return (
    <section aria-labelledby="audit" className="bg-sheet px-4 py-5 sm:px-6">
      <h2 id="audit" className="wide text-xl font-bold">
        Daily review
      </h2>
      <p className="mb-4 mt-1 text-soft">A summary of the last 24 hours and what to change.</p>
      <button className="button" onClick={run} disabled={running}>
        {running ? "Reviewing" : "Review the last 24 hours"}
      </button>
      {error && (
        <p role="alert" className="mt-3 text-stop">
          The review could not be made. Try again.
        </p>
      )}
      <ul className="mt-5 space-y-5">
        {reports.map((r) => (
          <li key={r.id} className="border-t border-rule pt-4">
            <p className="text-soft">{new Date(r.timestamp).toLocaleString("en-GB")}</p>
            <p className="font-bold">Risk: {r.risk_level}</p>
            <p>{r.summary}</p>
            {r.recommendations.length > 0 && (
              <ul className="mt-2 list-disc pl-5">
                {r.recommendations.map((x, i) => (
                  <li key={i}>{x}</li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export default function Proof({ agents, name }: { agents: Agent[]; name: (a: string) => string }) {
  const [picked, setPicked] = useState("");
  const agent = agents.find((a) => a.address === picked) ?? agents[0];

  return (
    <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <section aria-labelledby="proof" className="bg-sheet px-4 py-5 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="proof" className="wide text-xl font-bold">
            Receipts
          </h2>
          {agent && (
            <select
              aria-label="Agent"
              value={agent.address}
              onChange={(e) => setPicked(e.target.value)}
              className="border border-ink/35 bg-sheet px-2 py-1.5"
            >
              {agents.map((a) => (
                <option key={a.address} value={a.address}>
                  {a.name || short(a.address)}
                </option>
              ))}
            </select>
          )}
        </div>
        <p className="mb-5 mt-1 max-w-[65ch] text-soft">
          Every decision is signed together with the exact rules it was made under and linked to
          the one before. A changed or deleted receipt breaks the chain.
        </p>
        {agent ? (
          <Receipts key={agent.address} agent={agent} name={name} />
        ) : (
          <p className="text-soft">Receipts appear once an agent has asked for a payment.</p>
        )}
      </section>
      <Audit />
    </div>
  );
}
