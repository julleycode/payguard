"use client";

import { useRef, useState } from "react";
import { api } from "@/lib/api";
import { money, short } from "@/lib/text";
import type { Agent } from "@/lib/types";

const list = (text: FormDataEntryValue | null) =>
  String(text ?? "")
    .split(/[\s,]+/)
    .filter(Boolean);

const message = (e: unknown) => (e instanceof Error ? e.message : "That did not work");

function limits(form: FormData, managed: boolean) {
  const above = String(form.get("approve_above") ?? "").trim();
  return {
    daily_cap: Number(form.get("daily_cap")),
    max_per_tx: Number(form.get("max_per_tx")),
    ...(managed && {
      approve_above: above ? Number(above) : null,
      recipients: list(form.get("recipients")),
      contracts: Object.fromEntries(list(form.get("contracts")).map((a) => [a, "swap"])),
    }),
  };
}

function Field({ label, hint, ...props }: React.ComponentProps<"input"> & { label: string; hint?: string }) {
  return (
    <label className="block">
      <span className="font-semibold">{label}</span>
      <input className="field mt-1" autoComplete="off" {...props} />
      {hint && <span className="mt-1 block text-[13px] text-soft">{hint}</span>}
    </label>
  );
}

function LimitFields({ agent, managed }: { agent?: Agent; managed: boolean }) {
  const amount = { type: "number", step: "any", min: "0", inputMode: "decimal" as const };
  return (
    <>
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Per day, in dollars" name="daily_cap" required {...amount} defaultValue={agent?.daily_cap ?? 20} />
        <Field label="Per payment" name="max_per_tx" required {...amount} defaultValue={agent?.max_per_tx ?? 5} />
        {managed && (
          <Field
            label="Ask me above"
            name="approve_above"
            {...amount}
            defaultValue={agent?.approve_above ?? ""}
            placeholder="Never"
          />
        )}
      </div>
      {managed && (
        <>
          <Field
            label="Who it may pay"
            name="recipients"
            defaultValue={agent?.recipients?.join(" ") ?? ""}
            placeholder="0x… 0x…"
            hint="Addresses, separated by spaces. A single * allows everyone, which removes the best protection against prompt injection."
          />
          <Field
            label="Where it may swap"
            name="contracts"
            defaultValue={Object.keys(agent?.contracts ?? {}).join(" ")}
            placeholder="None"
            hint="Contract addresses of exchanges, such as the Uniswap router."
          />
        </>
      )}
    </>
  );
}

function AgentRow({ agent, onChange }: { agent: Agent; onChange: () => Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = agent.status === "active";
  const used = agent.daily_cap ? Math.min(1, agent.spent_today / agent.daily_cap) : 1;

  async function change(changes: object) {
    setBusy(true);
    setError(null);
    try {
      await api.changeAgent(agent.address, changes);
      setEditing(false);
      await onChange();
    } catch (e) {
      setError(message(e));
    }
    setBusy(false);
  }

  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const { contracts, ...rest } = limits(new FormData(e.currentTarget), agent.managed);
    // Contracts allowed as plain payees keep that role
    const kept = contracts && Object.fromEntries(
      Object.keys(contracts).map((a) => [a, agent.contracts?.[a] ?? "swap"]),
    );
    await change({ ...rest, ...(kept && { contracts: kept }) });
  }

  return (
    <li className="border-t border-rule px-4 py-5 sm:px-6">
      <div className="grid items-center gap-x-8 gap-y-3 lg:grid-cols-[minmax(0,3fr)_minmax(0,4fr)_17rem]">
        <div className="min-w-0">
          <h3 className="truncate text-lg font-bold">{agent.name || short(agent.address)}</h3>
          <p className="text-[13px] text-soft">
            <span title={agent.address}>{short(agent.address)}</span>,{" "}
            {agent.managed ? "PayGuard holds the key" : "holds its own key"}
          </p>
        </div>
        <div>
          <p className="num">
            <strong>{money(agent.spent_today)}</strong> of {money(agent.daily_cap)} today
          </p>
          <div className="my-1.5 h-2 bg-paper">
            <div className="h-full bg-pass" style={{ width: `${used * 100}%` }} />
          </div>
          <p className="num text-[13px] text-soft">
            Up to {money(agent.max_per_tx)} per payment
            {agent.approve_above !== null && `. Asks you above ${money(agent.approve_above)}`}
          </p>
        </div>
        <div className="flex items-center gap-2 lg:justify-end">
          <button className="button-plain" onClick={() => setEditing(!editing)} aria-expanded={editing}>
            Change limits
          </button>
          <button
            className="button-plain lg:min-w-28"
            disabled={busy}
            onClick={() => change({ status: active ? "frozen" : "active" })}
          >
            {active ? "Freeze" : "Unfreeze"}
          </button>
        </div>
      </div>
      {!active && (
        <p className="mt-2 font-semibold text-stop">Frozen. Every payment of this agent is stopped.</p>
      )}
      {editing && (
        <form onSubmit={save} className="mt-5 max-w-3xl space-y-4">
          <LimitFields agent={agent} managed={agent.managed} />
          <button className="button" disabled={busy}>
            Save limits
          </button>
        </form>
      )}
      {error && (
        <p role="alert" className="mt-3 text-stop">
          {error}
        </p>
      )}
    </li>
  );
}

function NewAgent({ onChange }: { onChange: () => Promise<void> }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [token, setToken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function create(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const made = await api.createWallet({ name: form.get("name"), ...limits(form, true) });
      setToken(made.token);
      await onChange();
    } catch (e) {
      setError(message(e));
    }
    setBusy(false);
  }

  const config =
    token &&
    JSON.stringify(
      {
        mcpServers: {
          payguard: {
            command: "python",
            args: ["/path/to/payguard/payguard_mcp.py"],
            env: { PAYGUARD_URL: "https://your-payguard-server", PAYGUARD_WALLET_TOKEN: token },
          },
        },
      },
      null,
      2,
    );

  return (
    <>
      <button className="button" onClick={() => dialog.current?.showModal()}>
        New agent
      </button>
      <dialog
        ref={dialog}
        onClose={() => {
          setToken(null);
          setError(null);
        }}
        aria-labelledby="new-agent"
        className="m-auto w-[min(44rem,calc(100vw-2rem))] bg-sheet p-6 text-ink"
      >
        <h2 id="new-agent" className="wide text-xl font-bold">
          {config ? "Connect the agent" : "New agent"}
        </h2>
        {config ? (
          <div className="mt-3 space-y-4">
            <p>
              Add this to the settings of Claude, Cursor or another MCP client. The token is shown
              only now, so copy it before you close this window.
            </p>
            <pre className="overflow-x-auto bg-ink p-4 text-[13px] text-sheet">{config}</pre>
            <div className="flex gap-2">
              <button className="button" onClick={() => navigator.clipboard.writeText(config)}>
                Copy
              </button>
              <button className="button-plain" onClick={() => dialog.current?.close()}>
                Close
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={create} className="mt-3 space-y-4">
            <p>PayGuard creates a wallet and keeps its key. The agent only gets a token.</p>
            <Field label="Name" name="name" required maxLength={100} />
            <LimitFields managed />
            {error && (
              <p role="alert" className="text-stop">
                {error}
              </p>
            )}
            <div className="flex gap-2">
              <button className="button" disabled={busy}>
                Create agent
              </button>
              <button type="button" className="button-plain" onClick={() => dialog.current?.close()}>
                Cancel
              </button>
            </div>
          </form>
        )}
      </dialog>
    </>
  );
}

export default function Agents({
  agents,
  canCreate,
  onChange,
}: {
  agents: Agent[];
  canCreate: boolean;
  onChange: () => Promise<void>;
}) {
  return (
    <section aria-labelledby="agents" className="bg-sheet">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-4 sm:px-6">
        <h2 id="agents" className="wide text-xl font-bold">
          Agents and their limits
        </h2>
        {canCreate ? (
          <NewAgent onChange={onChange} />
        ) : (
          <p className="text-soft">Set WALLET_MASTER_KEY on the server to create wallets here.</p>
        )}
      </div>
      <ul>
        {agents.map((a) => (
          <AgentRow key={a.address} agent={a} onChange={onChange} />
        ))}
      </ul>
      {!agents.length && (
        <p className="border-t border-rule px-4 py-8 text-soft sm:px-6">
          No agents yet. An agent also appears here by itself the first time it pays.
        </p>
      )}
    </section>
  );
}
