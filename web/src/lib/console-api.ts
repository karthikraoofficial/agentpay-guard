// The Console API (#384, #386, #387, #388). The session token lives only in the page's
// memory and goes to the API in the `Console-Session` header: never in browser storage,
// never in a URL. A key the API shows once is held in memory too, until the page is left.

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Role = "owner" | "member";

export type SandboxKeys = {
  agent_key: string;
  tenant_key: string;
  agent_id: string;
  payer_ref: string;
};

export type Session = {
  session_token: string;
  tenant_id: string;
  email: string;
  role: Role;
  expires_at: string;
  sandbox_keys: SandboxKeys | null;
};

export type ApiKey = {
  key_prefix: string;
  scopes: string[];
  agent_id: string | null;
  live: boolean;
  created_at: string;
  revoked_at: string | null;
};

export type MintedKey = Omit<ApiKey, "revoked_at"> & { api_key: string | null };

export type Agent = {
  agent_id: string;
  name: string;
  status: "active" | "disabled";
  created_at: string;
  external_ref: string | null;
};

export type Endpoint = {
  url: string;
  created_at: string;
  secret_rotated_at: string;
  secret: string | null;
};

export type Ping = {
  event_id: string;
  delivered: boolean;
  status: number | null;
  latency_ms: number;
  error: string | null;
};

export type Checklist = {
  first_decision_at: string | null;
  first_payment_at: string | null;
  webhook_endpoint_registered_at: string | null;
  first_webhook_delivered_at: string | null;
  done: boolean;
};

export type LiveTerms = {
  version: string;
  text: string;
  terms_hash: string;
  accepted: { version: string; email: string; accepted_at: string } | null;
};

export type Problem = { status: number; code: string; detail: string };
export type Result<T> = { ok: true; data: T } | { ok: false; problem: Problem };

const UNREACHABLE: Problem = {
  status: 0,
  code: "UNREACHABLE",
  detail: "We couldn't reach AgentPay Guard. Check your connection and try again.",
};

async function call<T>(path: string, init: RequestInit = {}): Promise<Result<T>> {
  try {
    const response = await fetch(`${API_URL}${path}`, {
      ...init,
      cache: "no-store",
      headers: { ...(init.body ? { "Content-Type": "application/json" } : {}), ...init.headers },
    });
    const body = response.status === 204 ? null : await response.json().catch(() => null);
    if (response.ok) return { ok: true, data: body as T };
    return {
      ok: false,
      problem: {
        status: response.status,
        code: body?.code ?? `HTTP_${response.status}`,
        detail: body?.detail ?? "Something went wrong.",
      },
    };
  } catch {
    return { ok: false, problem: UNREACHABLE };
  }
}

export function signUp(email: string, company: string): Promise<Result<unknown>> {
  return call("/v1/console/signup", { method: "POST", body: JSON.stringify({ email, company }) });
}

export function signIn(email: string): Promise<Result<unknown>> {
  return call("/v1/console/sign-in", { method: "POST", body: JSON.stringify({ email }) });
}

export function startSession(token: string): Promise<Result<Session>> {
  return call("/v1/console/session", { method: "POST", body: JSON.stringify({ token }) });
}

/** The calls a signed-in page makes, all with its one session. */
export class ConsoleClient {
  readonly #session: string;

  constructor(sessionToken: string) {
    this.#session = sessionToken;
  }

  #get<T>(path: string): Promise<Result<T>> {
    return call(`/v1/console${path}`, { headers: { "Console-Session": this.#session } });
  }

  // Each write carries the Idempotency-Key its caller made for this one action, so a
  // double click or a retry after a dropped connection does it once.
  #post<T>(path: string, key: string, body?: unknown): Promise<Result<T>> {
    return call(`/v1/console${path}`, {
      method: "POST",
      headers: { "Console-Session": this.#session, "Idempotency-Key": key },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }

  signOut(): Promise<Result<unknown>> {
    return call("/v1/console/sign-out", {
      method: "POST",
      headers: { "Console-Session": this.#session },
    });
  }

  checklist = () => this.#get<Checklist>("/checklist");
  keys = () => this.#get<{ data: ApiKey[] }>("/keys");
  agents = () => this.#get<{ data: Agent[] }>("/agents");
  endpoint = () => this.#get<Endpoint>("/webhook-endpoint");
  liveTerms = () => this.#get<LiveTerms>("/live-terms");

  mintKey = (key: string, body: { scopes: string[]; agent_id?: string; live?: boolean }) =>
    this.#post<MintedKey>("/keys", key, body);
  revokeKey = (key: string, prefix: string) =>
    this.#post<unknown>(`/keys/${encodeURIComponent(prefix)}/revoke`, key);
  addAgent = (key: string, name: string) => this.#post<Agent>("/agents", key, { name });
  setAgent = (key: string, agentId: string, action: "disable" | "enable") =>
    this.#post<Agent>(`/agents/${encodeURIComponent(agentId)}/${action}`, key);
  registerEndpoint = (key: string, url: string) =>
    this.#post<Endpoint>("/webhook-endpoint", key, { url });
  rotateSecret = (key: string) => this.#post<Endpoint>("/webhook-endpoint/rotate-secret", key);
  ping = (key: string) => this.#post<Ping>("/webhook-endpoint/test", key);
  acceptTerms = (key: string, version: string) =>
    this.#post<unknown>("/live-terms/accept", key, { version });
}
