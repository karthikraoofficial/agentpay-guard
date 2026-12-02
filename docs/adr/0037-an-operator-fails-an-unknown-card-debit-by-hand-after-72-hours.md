# An operator fails an unknown card debit by hand, after 72 hours and only on the rail's word

A card debit whose answer was lost is never sent again and never failed by the Guard (#331, ADR-0017). Only the rail's own payment, or a webhook, ends it. On 29 November every allowed Razorpay test debit got HTTP 500 with no payment made (#299), so such a Payment can stay `scheduled` for good, holding its amount in Spent this month and keeping the unsettled alert firing. Nothing in the Guard could settle it.

So an operator can fail one by hand: `uv run python -m api.admin fail-unknown-debit <payment_id> --tenant <id> --reason <text>` (#345, `core/unknown_debits.py`). It refuses, and changes nothing, unless all of these hold:

- **The outcome is unknown:** the Payment is `scheduled`, `debit_sent_at` is set, and it has no rail payment id.
- **The debit was sent at least 72 hours ago.** Razorpay settles or lists a card payment within hours, so three days of silence plus a clean lookup is strong evidence none was made.
- **The command's own lookup on the rail answers and shows no payment.** It doesn't trust an operator's reading of the Dashboard. A failed lookup, a rail this deployment doesn't reach, or a lost order is refused as a lookup fault; any payment the rail lists, in flight or settled, is refused, since the worker settles from that.

It then fails the Payment with `OPERATOR_FAILED_UNKNOWN_DEBIT` through the same transition every rail report uses: the Decision is Voided, freeing the Mandate's limit, the `payment` Audit record is written and the `payment.failed` Tenant event is published. The operator's reason is required and goes in that Audit record (`payment.operator_reason`), never in logs, metrics or the event. A Payment record without one keeps its exact byte format. The command can't record a capture. If the rail does capture later, the Payment stays failed and it is a Late capture (#344): the alert fires and the money is refunded at the rail.

## Considered Options

- **Fail it automatically after a wait.** Rejected in #331: the worker would be guessing, unattended. Here a person decides, with a stated reason, and the rail is checked at that moment.
- **Fail any scheduled Payment by hand.** Too broad: one in its notice period, or one the rail named, is the worker's to settle. Only unknown debits are stuck.
- **Let the operator also mark one captured.** Not needed: a capture is something the rail reports, and the worker applies it.
- **24 hours.** Too close to Razorpay's own settling time; 72 hours leaves a margin, and a stuck Payment costs little while it waits.

## Consequences

- An operator's word ends a Payment, so the Audit chain records who decided why. `verify` still holds.
- A wrong call is recoverable: a late capture is alerted and refunded, and the Agent pays again if it should.
