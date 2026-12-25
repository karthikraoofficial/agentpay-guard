/**
 * `verifyWebhook` against signatures made by the server's own signer
 * (core.domain.webhooks.signature), so the two can't drift apart.
 */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";

import { verifyWebhook, WebhookVerificationError } from "../src/index.js";
import { Harness } from "./harness.js";

let harness: Harness;

before(async () => {
  harness = await Harness.start();
});

after(async () => {
  await harness.stop();
});

const BODY = '{"id":"evt_1","type":"payment.captured","data":{"payment_id":"pay_1"}}';
const T = 1_800_000_000;

async function signed(body = BODY, t = T): Promise<{ header: string; secret: string }> {
  const made = await harness.control("sign", { body, t });
  return { header: made["header"] as string, secret: made["secret"] as string };
}

test("a webhook the server signed verifies and parses", async () => {
  const { header, secret } = await signed();

  const event = verifyWebhook(BODY, header, secret, { now: T + 10 });

  assert.equal(event["type"], "payment.captured");
});

test("raw bytes verify the same as a string", async () => {
  const { header, secret } = await signed();

  const event = verifyWebhook(new TextEncoder().encode(BODY), header, secret, { now: T });

  assert.equal(event["id"], "evt_1");
});

test("a tampered body is refused", async () => {
  const { header, secret } = await signed();

  assert.throws(
    () => verifyWebhook(BODY.replace("pay_1", "pay_2"), header, secret, { now: T }),
    WebhookVerificationError,
  );
});

test("the wrong secret is refused", async () => {
  const { header } = await signed();

  assert.throws(() => verifyWebhook(BODY, header, "whsec_other", { now: T }), /doesn't match/);
});

test("an old signature is refused as a replay, and the tolerance is adjustable", async () => {
  const { header, secret } = await signed();

  assert.throws(() => verifyWebhook(BODY, header, secret, { now: T + 301 }), /too old/);
  assert.ok(verifyWebhook(BODY, header, secret, { now: T + 301, tolerance: 600 }));
});

test("a malformed header is refused", () => {
  for (const header of ["", "t=abc,v1=00", "v1=00", "t=1"]) {
    assert.throws(() => verifyWebhook(BODY, header, "s", { now: T }), /malformed/);
  }
});

test("a signed body that isn't a JSON object is refused", async () => {
  const { header, secret } = await signed("[1,2]");

  assert.throws(() => verifyWebhook("[1,2]", header, secret, { now: T }), /JSON object/);
});
