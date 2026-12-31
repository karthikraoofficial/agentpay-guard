"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import {
  API_URL,
  ConsoleClient,
  signIn,
  signUp,
  startSession,
  type Agent,
  type ApiKey,
  type Checklist,
  type Endpoint,
  type LiveTerms,
  type Ping,
  type Problem,
  type Result,
  type SandboxKeys,
  type Session,
} from "@/lib/console-api";
import { snippets } from "@/lib/snippets";

const LINK_DEAD =
  "This sign-in link no longer works. It may have expired or been used already: ask for a new one below.";

// The console holds its session in memory only: leaving or reloading the page signs out.
export function ConsoleApp() {
  const [session, setSession] = useState<Session | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [redeeming, setRedeeming] = useState(false);

  useEffect(() => {
    const token = new URLSearchParams(window.location.hash.slice(1)).get("token");
    if (!token) return;
    // The token leaves the address bar at once, so it isn't kept in history or shared.
    window.history.replaceState(null, "", "/console");
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the token is only readable here
    setRedeeming(true);
    startSession(token).then((result) => {
      setRedeeming(false);
      if (result.ok) setSession(result.data);
      else setMessage(result.problem.status === 401 ? LINK_DEAD : result.problem.detail);
    });
  }, []);

  if (redeeming) return <Shell><p role="status">Signing you in…</p></Shell>;
  if (!session) return <Shell><SignedOut notice={message} /></Shell>;
  return (
    <Shell>
      <SignedIn
        session={session}
        onSignOut={() => {
          setSession(null);
          setMessage("You're signed out.");
        }}
      />
    </Shell>
  );
}

function Shell({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto w-full max-w-3xl flex-1 px-4 py-8 sm:px-6">
      <h1 className="text-2xl font-semibold">AgentPay Guard Console</h1>
      <div className="mt-6 space-y-8">{children}</div>
    </main>
  );
}

// --- Signed out --------------------------------------------------------------------

function SignedOut({ notice }: { notice: string | null }) {
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function send(event: FormEvent<HTMLFormElement>, kind: "signup" | "signin") {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email") ?? "").trim();
    setBusy(true);
    setError(null);
    const result =
      kind === "signup" ? await signUp(email, String(form.get("company") ?? "").trim()) : await signIn(email);
    setBusy(false);
    if (result.ok) setSent(email);
    else setError(result.problem.detail);
  }

  if (sent) {
    return (
      <p role="status">
        Check {sent}: if it can sign in, a link is on its way. It works once and for 15 minutes.
      </p>
    );
  }
  return (
    <>
      {notice && <p role="status" className="rounded border border-amber-300 bg-amber-50 p-3">{notice}</p>}
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <Section title="Start a sandbox">
        <p className="text-sm text-neutral-600">
          A sandbox pays on the mock rail only, with test keys, and comes with a Payer, an Agent
          and a Mandate already set up.
        </p>
        <form className="mt-3 grid gap-3 sm:grid-cols-[1fr_1fr_auto]" onSubmit={(e) => send(e, "signup")}>
          <Field label="Work email" name="email" type="email" autoComplete="email" />
          <Field label="Company" name="company" autoComplete="organization" />
          <Button type="submit" disabled={busy} className="self-end">Sign up</Button>
        </form>
      </Section>
      <Section title="Sign in">
        <form className="mt-3 grid gap-3 sm:grid-cols-[1fr_auto]" onSubmit={(e) => send(e, "signin")}>
          <Field label="Email" name="email" type="email" autoComplete="email" />
          <Button type="submit" disabled={busy} className="self-end">Email me a link</Button>
        </form>
      </Section>
    </>
  );
}

// --- Signed in ---------------------------------------------------------------------

type Shown = { agentKey: string | null; tenantKey: string | null; secret: string | null };

function SignedIn({ session, onSignOut }: { session: Session; onSignOut: () => void }) {
  const client = useRef(new ConsoleClient(session.session_token)).current;
  const owner = session.role === "owner";
  // What the API showed once, kept in memory for the snippets until the page is left.
  const [shown, setShown] = useState<Shown>({
    agentKey: session.sandbox_keys?.agent_key ?? null,
    tenantKey: session.sandbox_keys?.tenant_key ?? null,
    secret: null,
  });
  const [checklist, setChecklist] = useState<Checklist | null>(null);
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [endpoint, setEndpoint] = useState<Endpoint | null>(null);
  const [terms, setTerms] = useState<LiveTerms | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const pending = useRef(new Map<string, string>());

  const refresh = useCallback(async () => {
    const [c, k, a, e, t] = await Promise.all([
      client.checklist(),
      client.keys(),
      client.agents(),
      client.endpoint(),
      client.liveTerms(),
    ]);
    if (c.ok) setChecklist(c.data);
    if (k.ok) setKeys(k.data.data);
    if (a.ok) setAgents(a.data.data);
    setEndpoint(e.ok ? e.data : null);
    if (t.ok) setTerms(t.data);
    const failed = [c, k, a, t].find((r) => !r.ok);
    setProblem(failed && !failed.ok ? failed.problem : null);
  }, [client]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // One Idempotency-Key per action until it gets an answer: a double click, or a retry
  // after a dropped connection, does it once.
  async function act<T>(name: string, run: (key: string) => Promise<Result<T>>): Promise<T | null> {
    let key = pending.current.get(name);
    if (!key) {
      key = crypto.randomUUID();
      pending.current.set(name, key);
    }
    const result = await run(key);
    if (result.ok || result.problem.status !== 0) pending.current.delete(name);
    if (!result.ok) {
      setProblem(result.problem);
      return null;
    }
    setProblem(null);
    await refresh();
    return result.data;
  }

  const sandbox = session.sandbox_keys;
  const decideAgent = sandbox?.agent_id ?? agents[0]?.agent_id;

  return (
    <>
      <header className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-neutral-600">
          Signed in as {session.email} ({session.role}) · Tenant <code>{session.tenant_id}</code>
        </p>
        <Button
          onClick={async () => {
            await client.signOut();
            onSignOut();
          }}
        >
          Sign out
        </Button>
      </header>

      <div aria-live="polite">
        {problem && (
          <p role="alert" className="rounded border border-red-300 bg-red-50 p-3 text-red-800">
            {problem.code}: {problem.detail}
          </p>
        )}
      </div>

      {sandbox && <FirstKeys keys={sandbox} />}

      <Section title="Integration checklist">
        <ChecklistView checklist={checklist} />
      </Section>

      <Section title="API keys">
        <KeysView
          keys={keys}
          owner={owner}
          liveAllowed={terms?.accepted != null}
          onMint={async (scopes, live) => {
            const made = await act(`mint:${scopes.join(",")}:${live}`, (k) =>
              client.mintKey(k, {
                scopes,
                live,
                ...(scopes.length === 1 && scopes[0] === "decide" && decideAgent
                  ? { agent_id: decideAgent }
                  : {}),
              }),
            );
            if (made?.api_key) {
              const keyText = made.api_key;
              setShown((s) => (scopes.includes("decide") ? { ...s, agentKey: keyText } : { ...s, tenantKey: keyText }));
            }
            return made?.api_key ?? null;
          }}
          onRevoke={(prefix) => act(`revoke:${prefix}`, (k) => client.revokeKey(k, prefix))}
        />
      </Section>

      {owner && terms && (
        <Section title="Live keys">
          <TermsView terms={terms} onAccept={() => act("terms", (k) => client.acceptTerms(k, terms.version))} />
        </Section>
      )}

      <Section title="Agents">
        <AgentsView
          agents={agents}
          onAdd={(name) => act(`agent:${name}`, (k) => client.addAgent(k, name))}
          onToggle={(agent) =>
            act(`toggle:${agent.agent_id}:${agent.status}`, (k) =>
              client.setAgent(k, agent.agent_id, agent.status === "active" ? "disable" : "enable"),
            )
          }
        />
      </Section>

      <Section title="Webhook endpoint">
        <WebhookView
          endpoint={endpoint}
          onRegister={async (url) => {
            const made = await act(`endpoint:${url}`, (k) => client.registerEndpoint(k, url));
            if (made?.secret) setShown((s) => ({ ...s, secret: made.secret }));
          }}
          onRotate={async () => {
            const made = await act("rotate", (k) => client.rotateSecret(k));
            if (made?.secret) setShown((s) => ({ ...s, secret: made.secret }));
          }}
          onPing={() => act("ping", (k) => client.ping(k))}
          secret={shown.secret}
        />
      </Section>

      <Section title="Snippets">
        <SnippetsView shown={shown} payerRef={sandbox?.payer_ref ?? "your-payer-ref"} />
      </Section>
    </>
  );
}

function FirstKeys({ keys }: { keys: SandboxKeys }) {
  return (
    <section aria-labelledby="first-keys" className="rounded border border-amber-300 bg-amber-50 p-4">
      <h2 id="first-keys" className="font-semibold">Your sandbox keys: copy them now</h2>
      <p className="mt-1 text-sm">
        They are shown once, here, and never again. Give your Agent only the decide key.
      </p>
      <dl className="mt-3 space-y-3 text-sm">
        <Secret label="Agent key (decide, bound to your sandbox Agent)" value={keys.agent_key} />
        <Secret label="Tenant key (consent, manage: for your back end)" value={keys.tenant_key} />
        <div>
          <dt className="font-medium">Payer ref</dt>
          <dd><code>{keys.payer_ref}</code></dd>
        </div>
      </dl>
    </section>
  );
}

const STEPS: { field: keyof Omit<Checklist, "done">; label: string }[] = [
  { field: "first_decision_at", label: "First Decision" },
  { field: "first_payment_at", label: "First Payment" },
  { field: "webhook_endpoint_registered_at", label: "Webhook endpoint registered" },
  { field: "first_webhook_delivered_at", label: "First webhook delivered" },
];

function ChecklistView({ checklist }: { checklist: Checklist | null }) {
  if (!checklist) return <p className="text-sm text-neutral-500">Loading…</p>;
  return (
    <ol className="space-y-1 text-sm">
      {STEPS.map(({ field, label }) => {
        const at = checklist[field];
        return (
          <li key={field}>
            <span aria-hidden>{at ? "✓" : "○"}</span> {label}
            <span className="text-neutral-500">: {at ? new Date(at).toLocaleString() : "not yet"}</span>
          </li>
        );
      })}
    </ol>
  );
}

function KeysView({
  keys,
  owner,
  liveAllowed,
  onMint,
  onRevoke,
}: {
  keys: ApiKey[];
  owner: boolean;
  liveAllowed: boolean;
  onMint: (scopes: string[], live: boolean) => Promise<string | null>;
  onRevoke: (prefix: string) => Promise<unknown>;
}) {
  const [made, setMade] = useState<string | null>(null);
  return (
    <>
      <ul className="divide-y text-sm">
        {keys.map((k) => (
          <li key={k.key_prefix} className="flex flex-wrap items-center justify-between gap-2 py-2">
            <span>
              <code>{k.key_prefix}…</code> {k.scopes.join(", ")}
              {k.live && <strong className="ml-1">live</strong>}
              {k.agent_id && <span className="text-neutral-500"> · bound to {k.agent_id}</span>}
              {k.revoked_at && <span className="text-neutral-500"> · revoked</span>}
            </span>
            {owner && !k.revoked_at && (
              <Button onClick={() => onRevoke(k.key_prefix)} aria-label={`Revoke key ${k.key_prefix}`}>
                Revoke
              </Button>
            )}
          </li>
        ))}
      </ul>
      {owner ? (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button onClick={async () => setMade(await onMint(["decide"], false))}>New decide key</Button>
          <Button onClick={async () => setMade(await onMint(["consent", "manage"], false))}>
            New consent + manage key
          </Button>
          {liveAllowed && (
            <Button onClick={async () => setMade(await onMint(["decide"], true))}>New live decide key</Button>
          )}
        </div>
      ) : (
        <p className="mt-2 text-sm text-neutral-500">Only an owner can make or revoke keys.</p>
      )}
      {made && (
        <dl className="mt-3 text-sm">
          <Secret label="Your new key: copy it now, it is never shown again" value={made} />
        </dl>
      )}
    </>
  );
}

function TermsView({ terms, onAccept }: { terms: LiveTerms; onAccept: () => Promise<unknown> }) {
  return (
    <>
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-neutral-50 p-3 text-sm">{terms.text}</pre>
      {terms.accepted ? (
        <p className="mt-2 text-sm">
          Version {terms.accepted.version} accepted by {terms.accepted.email} on{" "}
          {new Date(terms.accepted.accepted_at).toLocaleString()}. A live key decides, but moves no
          money until a live rail is connected for your Tenant.
        </p>
      ) : (
        <Button className="mt-2" onClick={onAccept}>Accept version {terms.version}</Button>
      )}
    </>
  );
}

function AgentsView({
  agents,
  onAdd,
  onToggle,
}: {
  agents: Agent[];
  onAdd: (name: string) => Promise<unknown>;
  onToggle: (agent: Agent) => Promise<unknown>;
}) {
  return (
    <>
      <ul className="divide-y text-sm">
        {agents.map((a) => (
          <li key={a.agent_id} className="flex flex-wrap items-center justify-between gap-2 py-2">
            <span>
              {a.name} <code className="text-neutral-500">{a.agent_id}</code> · {a.status}
            </span>
            <Button onClick={() => onToggle(a)}>{a.status === "active" ? "Disable" : "Enable"}</Button>
          </li>
        ))}
      </ul>
      <form
        className="mt-3 grid gap-3 sm:grid-cols-[1fr_auto]"
        onSubmit={async (event) => {
          event.preventDefault();
          const form = event.currentTarget;
          const name = String(new FormData(form).get("name") ?? "").trim();
          if (name && (await onAdd(name))) form.reset();
        }}
      >
        <Field label="New Agent's name" name="name" />
        <Button type="submit" className="self-end">Add Agent</Button>
      </form>
    </>
  );
}

function WebhookView({
  endpoint,
  secret,
  onRegister,
  onRotate,
  onPing,
}: {
  endpoint: Endpoint | null;
  secret: string | null;
  onRegister: (url: string) => Promise<unknown>;
  onRotate: () => Promise<unknown>;
  onPing: () => Promise<Ping | null>;
}) {
  const [ping, setPing] = useState<Ping | null>(null);
  return (
    <>
      {endpoint && (
        <p className="text-sm">
          Sending to <code>{endpoint.url}</code>
        </p>
      )}
      <form
        className="mt-3 grid gap-3 sm:grid-cols-[1fr_auto]"
        onSubmit={(event) => {
          event.preventDefault();
          onRegister(String(new FormData(event.currentTarget).get("url") ?? "").trim());
        }}
      >
        <Field label="HTTPS endpoint URL" name="url" type="url" placeholder="https://example.com/webhooks" />
        <Button type="submit" className="self-end">{endpoint ? "Move endpoint" : "Register"}</Button>
      </form>
      {endpoint && (
        <div className="mt-3 flex flex-wrap gap-2">
          <Button onClick={async () => setPing(await onPing())}>Send a test ping</Button>
          <Button onClick={onRotate}>Rotate signing secret</Button>
        </div>
      )}
      <div aria-live="polite" className="mt-2 text-sm">
        {ping &&
          (ping.delivered
            ? `Delivered: your endpoint answered ${ping.status} in ${ping.latency_ms} ms.`
            : `Not delivered: ${ping.status ? `your endpoint answered ${ping.status}` : ping.error}.`)}
      </div>
      {secret && (
        <dl className="mt-3 text-sm">
          <Secret label="Signing secret: copy it now, it is never shown again" value={secret} />
        </dl>
      )}
    </>
  );
}

function SnippetsView({ shown, payerRef }: { shown: Shown; payerRef: string }) {
  const filled = snippets({
    API_URL: API_URL.replace(/\/+$/, ""),
    AGENT_KEY: shown.agentKey ?? "apg_test_...",
    PAYER_REF: payerRef,
    WEBHOOK_SECRET: shown.secret ?? "whsec_...",
  });
  return (
    <div className="space-y-6">
      {!shown.agentKey && (
        <p className="text-sm text-neutral-600">
          Make a decide key above to see it filled in here. Keys are never kept after you leave.
        </p>
      )}
      {filled.map((s) => (
        <div key={s.id}>
          <h3 className="font-medium">{s.title}</h3>
          <p className="text-sm text-neutral-600">{s.note}</p>
          {s.install && <Code text={s.install} label={`${s.title}: install`} />}
          <Code text={s.code} label={s.title} />
        </div>
      ))}
    </div>
  );
}

// --- Small pieces ------------------------------------------------------------------

function Section({ title, children }: { title: string; children: ReactNode }) {
  const id = title.toLowerCase().replace(/\W+/g, "-");
  return (
    <section aria-labelledby={id}>
      <h2 id={id} className="mb-2 text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

function Field({ label, name, ...input }: { label: string; name: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="grid gap-1 text-sm">
      <span className="font-medium">{label}</span>
      <input name={name} required className="rounded border border-neutral-300 px-3 py-2" {...input} />
    </label>
  );
}

function Button({ className = "", ...props }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      className={`rounded bg-neutral-900 px-3 py-2 text-sm font-medium text-white hover:bg-neutral-700 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 disabled:opacity-50 ${className}`}
      {...props}
    />
  );
}

function Secret({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="font-medium">{label}</dt>
      <dd className="mt-1 flex flex-wrap items-center gap-2">
        <code className="break-all rounded bg-white px-2 py-1">{value}</code>
        <CopyButton text={value} label={label} />
      </dd>
    </div>
  );
}

function Code({ text, label }: { text: string; label: string }) {
  return (
    <div className="relative mt-2">
      <pre className="overflow-x-auto rounded bg-neutral-900 p-3 pr-20 text-xs text-neutral-100">
        <code>{text}</code>
      </pre>
      <CopyButton text={text} label={label} className="absolute right-2 top-2" />
    </div>
  );
}

function CopyButton({ text, label, className = "" }: { text: string; label: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      className={className}
      aria-label={`Copy ${label}`}
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      }}
    >
      {copied ? "Copied" : "Copy"}
    </Button>
  );
}
