/**
 * The real app, for these tests: `python -m tests.sdk.ts_harness` from the repo root, on
 * the memory store, with test-only `/_harness/...` routes to set up a World, answer as the
 * Payer and move the clock. Set AGENTPAY_REPO_ROOT if the repo isn't four levels up.
 */
import { type ChildProcess, spawn } from "node:child_process";
import { dirname, resolve } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";

import { Guard, type GuardOptions, type Json, type Merchant, type Money } from "../src/index.js";

// dist-test/test/harness.js -> the repo root
const ROOT =
  process.env["AGENTPAY_REPO_ROOT"] ?? resolve(dirname(fileURLToPath(import.meta.url)), "../../../..");

export const SHOP: Merchant = { id: "m_1", name: "FreshMart", mcc: "5411" };
export const SMALL: Money = { minor: 1_250_00, currency: "INR" }; // allowed
export const LARGE: Money = { minor: 6_000_00, currency: "INR" }; // a step_up on the phase-1 packs

export class Harness {
  private constructor(
    readonly baseUrl: string,
    private readonly child: ChildProcess,
  ) {}

  static async start(): Promise<Harness> {
    const child = spawn("uv", ["run", "python", "-m", "tests.sdk.ts_harness"], {
      cwd: ROOT,
      stdio: ["pipe", "pipe", "inherit"],
    });
    const lines = createInterface({ input: child.stdout! });
    const baseUrl = await new Promise<string>((ok, fail) => {
      child.once("exit", (code) => fail(new Error(`the harness exited with ${code}`)));
      lines.on("line", (line) => {
        if (line.startsWith("READY ")) ok(line.slice("READY ".length).trim());
      });
    });
    return new Harness(baseUrl, child);
  }

  async stop(): Promise<void> {
    const exited = new Promise((ok) => this.child.once("exit", ok));
    this.child.stdin!.end();
    await exited;
  }

  async control(path: string, body: Json = {}): Promise<Json> {
    const response = await fetch(`${this.baseUrl}/_harness/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(`/_harness/${path}: ${response.status} ${await response.text()}`);
    return (await response.json()) as Json;
  }

  async world(options: GuardOptions = {}): Promise<World> {
    const made = await this.control("world");
    return new World(this, made, options);
  }
}

/**
 * A Tenant whose Payer has an External ref and whose Mandate can be paid, a Guard on a
 * decide-only key bound to its Agent, and a record of every call the SDK made.
 */
export class World {
  readonly id: string;
  readonly payerRef: string;
  readonly key: string;
  readonly wideKey: string;
  /** Each call's request body (`sent`) and JSON answer (`body`). */
  readonly calls: { method: string; path: string; sent: Json | null; body: Json | null }[] = [];
  readonly guard: Guard;
  /** Runs at the SDK's next wait, once. */
  onWait: (() => Promise<void>) | null = null;
  /** Replace the network, for a test that loses an answer. */
  network: typeof fetch = fetch;

  constructor(
    readonly harness: Harness,
    made: Json,
    options: GuardOptions,
  ) {
    this.id = made["world"] as string;
    this.payerRef = made["payer_ref"] as string;
    this.key = made["key"] as string;
    this.wideKey = made["wide_key"] as string;
    this.guard = this.guardFor(this.key, options);
  }

  guardFor(key: string, options: GuardOptions = {}): Guard {
    const spy: typeof fetch = async (input, init) => {
      const response = await this.network(input, init);
      const url = new URL(String(input));
      const copy = response.clone();
      let body: Json | null = null;
      if (copy.headers.get("content-type")?.startsWith("application/json")) {
        body = (await copy.json()) as Json;
      }
      const sent = typeof init?.body === "string" ? (JSON.parse(init.body) as Json) : null;
      this.calls.push({ method: init?.method ?? "GET", path: url.pathname, sent, body });
      return response;
    };
    return new Guard(key, {
      baseUrl: this.harness.baseUrl,
      fetch: spy,
      sleep: async (seconds) => {
        await this.harness.control("advance", { seconds });
        const run = this.onWait;
        this.onWait = null;
        if (run) await run();
      },
      ...options,
    });
  }

  pay(amount: Money = SMALL, options: Parameters<Guard["pay"]>[3] = {}) {
    return this.guard.pay(this.payerRef, amount, SHOP, options);
  }

  posts(path: string): number {
    return this.calls.filter((c) => c.method === "POST" && c.path === path).length;
  }

  consentRequest(): string {
    const stepUps = this.calls.filter(
      (c) => c.path === "/v1/decisions" && c.body !== null && c.body["step_up"],
    );
    const last = stepUps.at(-1);
    if (!last) throw new Error("no step_up yet");
    return (last.body!["step_up"] as Json)["consent_request_id"] as string;
  }

  async answer(how: "approve" | "decline"): Promise<void> {
    const done = await this.harness.control("answer", {
      world: this.id,
      how,
      consent_request_id: this.consentRequest(),
    });
    if (done["status"] !== 200) throw new Error(`answering ${how} got ${done["status"]}`);
  }

  answerWhenAsked(how: "approve" | "decline"): void {
    this.onWait = () => this.answer(how);
  }

  async decisions(): Promise<number> {
    return (await this.harness.control("decisions", { world: this.id }))["decisions"] as number;
  }
}
