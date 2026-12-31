/**
 * The TypeScript SDK against the real app (#381): the same scenarios as the Python SDK's
 * tests (tests/sdk/test_guard_sdk.py), through `Guard` over real HTTP.
 */
import assert from "node:assert/strict";
import { after, before, describe, test } from "node:test";

import { GuardError, KeyTooWideError, money } from "../src/index.js";
import { Harness, LARGE, SHOP, SMALL, type World } from "./harness.js";

let harness: Harness;

before(async () => {
  harness = await Harness.start();
});

after(async () => {
  // Every Audit chain verifies and every Decision replays byte-identical.
  await harness.control("verify");
  await harness.stop();
});

const world = (options = {}): Promise<World> => harness.world(options);

describe("pay", () => {
  test("an allowed payment is paid", async () => {
    const w = await world();

    const result = await w.pay();

    assert.deepEqual([result.status, result.outcome, result.reasonCodes], ["paid", "allow", []]);
    assert.ok(result.paid && result.paymentId && result.paymentStatus);
    assert.equal(w.posts("/v1/payments"), 1);
  });

  test("a step_up waits for the Payer, then pays", async () => {
    const w = await world();
    w.answerWhenAsked("approve");

    const result = await w.pay(LARGE);

    assert.deepEqual([result.status, result.outcome], ["paid", "step_up"]);
    assert.ok(result.paymentId);
  });

  test("a declined step_up is never paid", async () => {
    const w = await world();
    w.answerWhenAsked("decline");

    const result = await w.pay(LARGE);

    assert.deepEqual([result.status, result.outcome], ["declined", "step_up"]);
    assert.equal(result.paymentId, null);
    assert.equal(w.posts("/v1/payments"), 0);
  });

  test("an unanswered step_up that expires is never paid", async () => {
    const w = await world({ pollInterval: 600, maxWait: 3600 });

    const result = await w.pay(LARGE);

    assert.deepEqual([result.status, result.paymentId], ["expired", null]);
    assert.equal(w.posts("/v1/payments"), 0);
  });

  test("a wait that runs out leaves it pending, and resume finishes it", async () => {
    const w = await world({ pollInterval: 1, maxWait: 3 });

    const pending = await w.pay(LARGE);
    assert.deepEqual([pending.status, pending.paymentId], ["pending", null]);
    assert.equal(w.posts("/v1/payments"), 0);

    await w.answer("approve");
    const done = await w.guard.resume(pending.decisionId);

    assert.equal(done.status, "paid");
    assert.equal(done.decisionId, pending.decisionId);
  });

  test("a block is reported with its reasons and never paid", async () => {
    const w = await world();

    const result = await w.pay(money(900_000_00, "INR")); // over the Mandate's cap

    assert.deepEqual([result.status, result.outcome], ["blocked", "block"]);
    assert.ok(result.reasonCodes.length > 0);
    assert.equal(result.paymentId, null);
    assert.equal(w.posts("/v1/payments"), 0);
  });

  test("retrying after a timeout never pays twice", async () => {
    const w = await world();
    let lost = false;
    w.network = async (input, init) => {
      const response = await fetch(input, init);
      if (init?.method === "POST" && new URL(String(input)).pathname === "/v1/payments" && !lost) {
        lost = true;
        throw new Error("the answer never arrived");
      }
      return response;
    };

    await assert.rejects(w.pay(SMALL, { idempotencyKey: "purchase-1" }), /never arrived/);
    const retried = await w.pay(SMALL, { idempotencyKey: "purchase-1" });
    const again = await w.pay(SMALL, { idempotencyKey: "purchase-1" });

    assert.equal(retried.status, "paid");
    assert.equal(again.paymentId, retried.paymentId);
    assert.equal(again.decisionId, retried.decisionId);
    assert.equal(await w.decisions(), 1); // one Decision, not three
  });

  test("a purchase without a key is a new purchase each time", async () => {
    const w = await world();

    const first = await w.pay();
    const second = await w.pay();

    assert.notEqual(first.decisionId, second.decisionId);
  });

  test("an instruction is checked as an Intent first, and the Decision cites it", async () => {
    const w = await world();

    const result = await w.pay(SMALL, { instruction: "Buy this week's groceries from FreshMart" });

    assert.equal(result.status, "paid");
    assert.ok(result.intentId?.startsWith("int_"));
    const decision = w.calls.find((c) => c.method === "POST" && c.path === "/v1/decisions");
    assert.equal(decision?.sent?.["intent_id"], result.intentId);
  });
});

describe("the key", () => {
  test("a key that can do more than decide is refused before anything is sent", async () => {
    const w = await world();
    const wide = w.guardFor(w.wideKey);

    await assert.rejects(wide.pay(w.payerRef, SMALL, SHOP), KeyTooWideError);
    assert.equal(w.posts("/v1/decisions"), 0);
  });

  test("an API refusal is a GuardError with the API's code", async () => {
    const w = await world();

    await assert.rejects(
      w.guard.pay("no-such-payer", SMALL, SHOP),
      (error: unknown) =>
        error instanceof GuardError && error.status === 404 && error.code === "MANDATE_NOT_FOUND",
    );
  });

  test("an unknown key is a 401 GuardError", async () => {
    const w = await world();
    const stranger = w.guardFor("apg_test_not-a-real-key");

    await assert.rejects(
      stranger.checkKey(),
      (error: unknown) => error instanceof GuardError && error.code === "UNAUTHENTICATED",
    );
  });
});

describe("money", () => {
  test("is whole minor units, never a float", () => {
    assert.throws(() => money(12.5, "INR"), TypeError);
    assert.deepEqual(money(1250, "INR"), { minor: 1250, currency: "INR" });
  });
});
