# Changelog: agentpay-guard-sdk (Python)

This package follows [semver](https://semver.org). Its versions are its own, not the
AgentPay Guard server's. Each version is published from the Release tag `sdk-py-v<version>`.

## 0.1.0

The first release.

- `Guard.pay` checks the Intent when given an `instruction`, asks for a Decision, waits for
  the Payer on a step-up, and creates the Payment only for an allow or an approved step-up.
  `Guard.resume` picks up a wait that ran out.
- Safe to retry: the same `idempotency_key` never pays twice.
- A key wider than `decide` is refused with `KeyTooWideError`.
- `verify_webhook` checks a Tenant webhook's signature and age.
