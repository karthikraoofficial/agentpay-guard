# The first real rail is Razorpay card recurring payments, as an acquirer

AgentPay Guard decides first, then charges the Payer's Rail token on the Tenant's behalf (acquiring). The first real rail is Razorpay test mode using card recurring payments.

## Considered Options

- **Issuing** (the Agent holds a virtual card and the issuer asks us at authorisation time, as with Stripe Issuing). The rail would confirm the merchant's MCC. Rejected because it reverses the flow that Phases 1–3 built (the Decision would be triggered by the rail, under a ~2 s deadline) and it depends on Issuing access.
- **Stripe test mode.** Simpler to test headless, with native idempotency keys. Rejected in favour of Razorpay for the Indian-first story and an account already in hand.
- **UPI Reserve Pay** (single block, multiple debits). The best fit for agent payments in India, but it needs activation by Razorpay support and has no documented test mode. It is the target for a later swap behind the same port.

## Consequences

- The Declared MCC can never be confirmed, because the rail only knows the Merchant of record.
- No debit is instant. RBI e-mandate rules need a pre-debit notice, so a Payment is scheduled and settles later by webhook. The debit itself comes 36 hours and 5 minutes after the notice, as a second step (ADR-0017).
- Rail tokens are created by the Payer through Checkout, never by our API. ~~Test-mode tokens expire at 23:59:59 IST the day after registration, about 22 hours, not the 3 days Razorpay's docs give (measured in #75).~~ _(Updated: #299)_ A test token's `expired_at` looks like the end of the current month (IST) and moved on by a month when it passed; #75's reading was made just before a month end.
