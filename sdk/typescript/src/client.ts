/**
 * A client for the Agent-facing endpoints, and `Guard.pay`.
 *
 * The client holds a `decide` key and nothing else. It has no way to approve, decline or
 * otherwise resolve a Consent request: that belongs to the Payer and the Tenant's back end.
 */
import { randomUUID } from "node:crypto";

import { GuardError, KeyTooWideError } from "./errors.js";
import type { Json, LineItem, Merchant, Money, PayResult, PayStatus } from "./models.js";

export const DEFAULT_BASE_URL = "https://api.agentpay.example";
const WAITING = "pending";

export interface GuardOptions {
  readonly baseUrl?: string;
  /** Milliseconds before one API call is abandoned. Default 10 000. */
  readonly timeoutMs?: number;
  /** Seconds between looks at a step_up's approval. Default 2. */
  readonly pollInterval?: number;
  /** Seconds `pay` waits for an approval before it returns `pending`. Default 300. */
  readonly maxWait?: number;
  /** Only needed for a key that isn't bound to one Agent. */
  readonly agentId?: string;
  /** Allow a key that holds more than `decide`. Don't, for an Agent. */
  readonly allowWideKey?: boolean;
  /** For tests. */
  readonly fetch?: typeof fetch;
  /** For tests: wait this many seconds. */
  readonly sleep?: (seconds: number) => Promise<void>;
}

export interface PayOptions {
  /** The Payer's own words: when given, the cart is checked against them first. */
  readonly instruction?: string;
  readonly cart?: readonly LineItem[];
  /**
   * Pass the same key when you retry a purchase after a failure: the retry finds the
   * same Intent, Decision and Payment instead of making new ones. Without one, each call
   * is a new purchase.
   */
  readonly idempotencyKey?: string;
}

export interface DecisionOptions {
  readonly idempotencyKey: string;
  readonly intentId?: string;
  readonly lineItems?: readonly LineItem[];
  readonly agentReasoning?: string;
}

/**
 * Ask before paying, and pay only what the answer allows.
 *
 *     const guard = new Guard("apg_test_...", { baseUrl: "https://guard.example.com" });
 *     const result = await guard.pay("cust-1001", money(1250_00, "INR"),
 *       { id: "m_1", name: "FreshMart", mcc: "5411" });
 *     result.paid, result.reasonCodes
 */
export class Guard {
  readonly #key: string;
  readonly #baseUrl: string;
  readonly #timeoutMs: number;
  readonly #pollInterval: number;
  readonly #maxWait: number;
  readonly #agentId: string | undefined;
  readonly #allowWideKey: boolean;
  readonly #fetch: typeof fetch;
  readonly #sleep: (seconds: number) => Promise<void>;
  #keyChecked = false;

  constructor(apiKey: string, options: GuardOptions = {}) {
    this.#key = apiKey;
    this.#baseUrl = (options.baseUrl ?? DEFAULT_BASE_URL).replace(/\/+$/, "");
    this.#timeoutMs = options.timeoutMs ?? 10_000;
    this.#pollInterval = options.pollInterval ?? 2;
    this.#maxWait = options.maxWait ?? 300;
    this.#agentId = options.agentId;
    this.#allowWideKey = options.allowWideKey ?? false;
    this.#fetch = options.fetch ?? globalThis.fetch.bind(globalThis);
    this.#sleep =
      options.sleep ?? ((s) => new Promise((resolve) => setTimeout(resolve, s * 1000)));
  }

  // -- raw calls ----------------------------------------------------------------

  async #call(method: string, path: string, idempotencyKey?: string, body?: Json): Promise<Json> {
    const headers: Record<string, string> = { Authorization: `Bearer ${this.#key}` };
    if (idempotencyKey !== undefined) headers["Idempotency-Key"] = idempotencyKey;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const init: RequestInit = { method, headers, signal: AbortSignal.timeout(this.#timeoutMs) };
    if (body !== undefined) init.body = JSON.stringify(body);
    const response = await this.#fetch(`${this.#baseUrl}${path}`, init);
    const text = await response.text();
    if (response.status >= 400) {
      const problem = parseProblem(text);
      throw new GuardError(response.status, problem.code, problem.detail);
    }
    return JSON.parse(text) as Json;
  }

  /** The scopes of the key; throws KeyTooWideError unless it holds only `decide`. */
  async checkKey(): Promise<string[]> {
    const scopes = (await this.#call("GET", "/v1/api-keys/self"))["scopes"] as string[];
    if (!(scopes.length === 1 && scopes[0] === "decide") && !this.#allowWideKey) {
      throw new KeyTooWideError(
        `This key holds ${JSON.stringify(scopes)}. An Agent's key must hold only \`decide\`: ` +
          "make one with `create-key --scopes decide`.",
      );
    }
    this.#keyChecked = true;
    return scopes;
  }

  checkIntent(
    payerRef: string,
    instruction: string,
    merchant: Merchant,
    lineItems: readonly LineItem[],
    quotedTotal: Money,
    options: { readonly idempotencyKey: string },
  ): Promise<Json> {
    return this.#call(
      "POST",
      "/v1/intents",
      options.idempotencyKey,
      this.#withParty({
        payer_ref: payerRef,
        payer_instruction: instruction,
        merchant,
        line_items: lineItems,
        quoted_total: quotedTotal,
      }),
    );
  }

  requestDecision(
    payerRef: string,
    amount: Money,
    merchant: Merchant,
    options: DecisionOptions,
  ): Promise<Json> {
    const body: Json = this.#withParty({ payer_ref: payerRef, amount, merchant });
    if (options.intentId !== undefined) body["intent_id"] = options.intentId;
    if (options.lineItems?.length) body["line_items"] = options.lineItems;
    if (options.agentReasoning) body["agent_reasoning"] = options.agentReasoning;
    return this.#call("POST", "/v1/decisions", options.idempotencyKey, body);
  }

  getDecision(decisionId: string): Promise<Json> {
    return this.#call("GET", `/v1/decisions/${encodeURIComponent(decisionId)}`);
  }

  /**
   * Pay a Decision. The idempotency key is the Decision's own id, so however often this
   * is called, or retried after a timeout, the Decision is charged at most once.
   */
  createPayment(decisionId: string): Promise<Json> {
    return this.#call("POST", "/v1/payments", `pay-${decisionId}`, { decision_id: decisionId });
  }

  #withParty(body: Json): Json {
    if (this.#agentId !== undefined) body["agent_id"] = this.#agentId;
    return body;
  }

  // -- the whole flow -----------------------------------------------------------

  /**
   * Check the Intent (if `instruction` is given), ask for a Decision, wait for an approval
   * on a step_up, then pay. Pays only an allow or an approved step_up.
   */
  async pay(
    payerRef: string,
    amount: Money,
    merchant: Merchant,
    options: PayOptions = {},
  ): Promise<PayResult> {
    if (!this.#keyChecked) await this.checkKey();
    const key = options.idempotencyKey ?? `sdk-${randomUUID().replaceAll("-", "")}`;
    let intentId: string | null = null;
    if (options.instruction !== undefined) {
      const items = options.cart ?? [{ description: merchant.name, quantity: 1, unit_amount: amount }];
      const total = items.reduce((sum, i) => sum + i.quantity * i.unit_amount.minor, 0);
      const intent = await this.checkIntent(
        payerRef,
        options.instruction,
        merchant,
        items,
        { minor: total, currency: amount.currency },
        { idempotencyKey: `${key}:intent` },
      );
      intentId = intent["intent_id"] as string;
    }
    const decisionOptions: { -readonly [K in keyof DecisionOptions]: DecisionOptions[K] } = {
      idempotencyKey: `${key}:decision`,
    };
    if (intentId !== null) decisionOptions.intentId = intentId;
    if (options.cart !== undefined) decisionOptions.lineItems = options.cart;
    const decision = await this.requestDecision(payerRef, amount, merchant, decisionOptions);
    return this.#settle(decision, intentId);
  }

  /** Carry on a purchase `pay` left `pending`: wait again for the approval, then pay. */
  async resume(decisionId: string): Promise<PayResult> {
    return this.#settle(await this.getDecision(decisionId), null);
  }

  async #settle(first: Json, intentId: string | null): Promise<PayResult> {
    const reasons = first["reason_codes"] as string[];
    const outcome = first["outcome"] as string;
    const decisionId = first["decision_id"] as string;
    const result = (
      status: PayStatus,
      more: { paymentId?: string; paymentStatus?: string; reasonCodes?: string[] } = {},
    ): PayResult => ({
      status,
      outcome,
      reasonCodes: more.reasonCodes ?? reasons,
      decisionId,
      paymentId: more.paymentId ?? null,
      paymentStatus: more.paymentStatus ?? null,
      intentId,
      paid: status === "paid",
    });

    if (outcome === "block") return result("blocked");
    if (outcome === "step_up") {
      const decision = await this.#awaitApproval(first);
      const consent = decision["consent"] as { status: string; reason_codes?: string[] | null };
      if (consent.status === WAITING) return result("pending");
      if (consent.status === "declined" || consent.status === "expired") {
        return result(consent.status);
      }
      if (consent.status !== "approved") {
        // Blocked on approval: the Mandate no longer permits it.
        const codes = consent.reason_codes?.length ? consent.reason_codes : reasons;
        return result("blocked", { reasonCodes: codes });
      }
    }
    const payment = await this.createPayment(decisionId);
    return result("paid", {
      paymentId: payment["payment_id"] as string,
      paymentStatus: payment["status"] as string,
    });
  }

  /**
   * Poll until the Payer answers or `maxWait` passes. Time is counted in sleeps, so it
   * never depends on the wall clock.
   */
  async #awaitApproval(decision: Json): Promise<Json> {
    let waited = 0;
    let current = decision;
    while (consentStatus(current) === WAITING && waited < this.#maxWait) {
      await this.#sleep(this.#pollInterval);
      waited += this.#pollInterval;
      current = await this.getDecision(current["decision_id"] as string);
    }
    return current;
  }
}

function consentStatus(decision: Json): string {
  return (decision["consent"] as { status: string }).status;
}

function parseProblem(text: string): { code: string; detail: string } {
  try {
    const body = JSON.parse(text) as Json;
    if (typeof body["code"] === "string") {
      return { code: body["code"], detail: String(body["detail"] ?? "") };
    }
  } catch {
    // not JSON: fall through
  }
  return { code: "HTTP_ERROR", detail: text.slice(0, 200) };
}
