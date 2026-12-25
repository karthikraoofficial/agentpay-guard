/**
 * AgentPay Guard for TypeScript: ask before an Agent pays, and pay only what the answer
 * allows. Uses only `fetch` and Node's `crypto`; no runtime dependencies.
 */
export { DEFAULT_BASE_URL, Guard } from "./client.js";
export type { DecisionOptions, GuardOptions, PayOptions } from "./client.js";
export { GuardError, KeyTooWideError, WebhookVerificationError } from "./errors.js";
export { money } from "./models.js";
export type { Json, LineItem, Merchant, Money, PayResult, PayStatus } from "./models.js";
export { verifyWebhook } from "./webhook.js";
export type { VerifyOptions } from "./webhook.js";
