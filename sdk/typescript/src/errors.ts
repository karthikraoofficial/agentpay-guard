/** The API refused a request. `code` is its machine-readable problem code. */
export class GuardError extends Error {
  override readonly name = "GuardError";

  constructor(
    readonly status: number,
    readonly code: string,
    readonly detail: string,
  ) {
    super(`${status} ${code}: ${detail}`);
  }
}

/**
 * The API key can do more than decide. An Agent's key must hold only `decide`, or a
 * prompt-injected Agent could approve its own step-up.
 */
export class KeyTooWideError extends Error {
  override readonly name = "KeyTooWideError";
}

/** The signature is missing, malformed, wrong, or too old. */
export class WebhookVerificationError extends Error {
  override readonly name = "WebhookVerificationError";
}
