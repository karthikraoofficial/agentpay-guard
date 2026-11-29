# On one-time UPI the Payer approves every Payment at the rail

Every Payment so far was on a card: the Mandate's Rail token lets the Agent's Payments debit the card unattended, after a Pre-debit notice (ADR-0013, ADR-0017). PRD #298 adds **one-time UPI** as a second **Instrument kind**, chosen over UPI Autopay. On one-time UPI the Payer approves each payment in their UPI app, so **an Agent can never pay unattended there**: an allow only lets the Agent ask, and the money moves once the Payer says yes at the rail. This is a deliberate product choice for the demo. It shows the Guard deciding the same way whatever the instrument, and it keeps a real, end-to-end Razorpay journey within test mode's limits (#299: S2S UPI collect captures in about a second).

- **The Rail token names its Instrument kind** (`card` or `upi_once`) and holds no address. A card token serialises as it did before, so old Mandate snapshots replay byte-identical. Razorpay takes no `upi_once` token until #303.
- **The Payer gives a UPI address per Payment.** After an allow, the Agent makes the Payment as on a card, but nothing reaches the rail: it waits, scheduled, with `approve_by` set to the end of its Payment window. The Payer's app then sends the address the Payer typed with `POST /v1/payments/{id}/upi-collect`, using a `consent` key, as an approval does: the Payer acts, not the Agent. The Guard checks again that the Mandate and Agent still allow it, then passes the address to the rail's new `collect` call, keyed by Payment id (ADR-0014).
- **The address is kept only masked, on the Payment** (`as•••@okbank`), never on the Rail token, in the Audit chain or in a log (non-negotiable 7). The rail needs the raw address at payment time, and the Payer may use a different one each time, so it can't be fixed when the Mandate is granted.
- **Approval, decline and the window end settle it like any Payment.** An approval comes back as a debit that Rail webhooks, Reconciliation or Mock settle capture, as a card's does. A decline fails it and Voids the Decision. No address by `approve_by` fails it too, with `UPI_NOT_APPROVED`, through a worker step that asks no rail: nothing reached one. The sweep leaves a Payment waiting for the Payer alone. An address sent at or after `approve_by` is refused (`PAYMENT_WINDOW_CLOSED`), so an allow never turns into a late charge.
- **On the mock rail,** an address whose handle is `failure` declines, as Razorpay's `failure@razorpay` test address does, and any other approves.

We considered putting the masked address on the Rail token, as PRD #298 first said, with a mock-only approve and decline endpoint. That is simpler for the mock rail, but #303 would then need a second endpoint for the raw address, and the token would show an address the Payer might not use. We also considered a Demo control only, which would leave the real endpoint's shape to #303. The per-Payment call serves both rails with one endpoint.

## Consequences

- **A one-time UPI Decision can't be paid without the Payer.** Agents and Tenants should expect UPI Payments to fail with `UPI_NOT_APPROVED` when the Payer doesn't answer in time.
- **The `PaymentRail` port gains `collect`.** Razorpay's S2S UPI collect (#303) implements it; until then it refuses.
- **`approve_by` is fixed when the Payment is made.** A Demo control that ends a Payment window early doesn't move it.
- **A collect whose answer was lost** leaves the Payment scheduled with its masked address, and the reconciliation sweep asks the rail about it by Payment id, as for a card.
