/**
 * Verify a signed AgentPay Guard webhook.
 *
 *     X-AgentPay-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">
 *
 * Verify the RAW request body, byte for byte, before parsing it: a re-serialised body
 * won't match.
 */
import { createHmac, timingSafeEqual } from "node:crypto";

import { WebhookVerificationError } from "./errors.js";
import type { Json } from "./models.js";

export interface VerifyOptions {
  /** Seconds the signature's timestamp may be from now. Default 300. */
  readonly tolerance?: number;
  /** Unix seconds; for tests. */
  readonly now?: number;
}

/**
 * Check `signatureHeader` against `rawBody` and return the parsed event. Throws
 * WebhookVerificationError if the signature doesn't match (a wrong secret or a tampered
 * body) or its timestamp is more than `tolerance` seconds from now (a replay).
 */
export function verifyWebhook(
  rawBody: string | Uint8Array,
  signatureHeader: string,
  secret: string,
  options: VerifyOptions = {},
): Json {
  const body = typeof rawBody === "string" ? Buffer.from(rawBody, "utf8") : Buffer.from(rawBody);
  const parts = new Map<string, string>();
  for (const part of signatureHeader.split(",")) {
    const at = part.indexOf("=");
    if (at > 0) parts.set(part.slice(0, at).trim(), part.slice(at + 1).trim());
  }
  const t = parts.get("t");
  const claimed = parts.get("v1");
  if (t === undefined || claimed === undefined || !/^\d+$/.test(t)) {
    throw new WebhookVerificationError("the signature header is malformed");
  }
  const sentAt = Number(t);
  const expected = createHmac("sha256", secret)
    .update(Buffer.concat([Buffer.from(`${sentAt}.`, "utf8"), body]))
    .digest("hex");
  if (!sameText(expected, claimed)) {
    throw new WebhookVerificationError("the signature doesn't match the body");
  }
  const now = options.now ?? Date.now() / 1000;
  if (Math.abs(now - sentAt) > (options.tolerance ?? 300)) {
    throw new WebhookVerificationError("the signature is too old (or from the future)");
  }
  let event: unknown;
  try {
    event = JSON.parse(body.toString("utf8"));
  } catch {
    throw new WebhookVerificationError("the body isn't JSON");
  }
  if (event === null || typeof event !== "object" || Array.isArray(event)) {
    throw new WebhookVerificationError("the body isn't a JSON object");
  }
  return event as Json;
}

function sameText(a: string, b: string): boolean {
  const left = Buffer.from(a, "utf8");
  const right = Buffer.from(b, "utf8");
  return left.length === right.length && timingSafeEqual(left, right);
}
