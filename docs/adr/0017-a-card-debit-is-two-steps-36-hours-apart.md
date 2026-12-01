# A card debit is two steps, 36 hours apart

On Razorpay card recurring payments, a debit can't be made when the Agent pays. Indian rules need a pre-debit notice to the Payer first, and Razorpay refuses the debit until 36 hours and 5 minutes after the notice. This holds in test mode too (findings from the #75 prototype, posted on #74). So a Payment is made in two steps:

1. **At payment time,** `POST /v1/payments` saves the Payment and asks the rail to schedule it. Razorpay creates the order with its pre-debit notice and returns `debit_after`. The Payment is `scheduled`.
2. **When `debit_after` passes,** the worker checks again that the Mandate is active and the Agent enabled, then makes the debit. If either has changed, it fails and Voids the Payment instead. A webhook, or the reconciliation sweep, settles it as captured or failed.

The Payment window (15 minutes) limits only step 1, when the Agent may start paying. It doesn't cover the debit itself, which the rail controls. Checking the Mandate again at step 2 keeps "a Revocation stops even an allow that was already given" true across the day and a half.

## Considered Options

- **Debit at payment time.** Not possible on this rail: Razorpay refuses it.
- **Send the notice at Decision time instead.** That would notify the Payer about payments the Agent may never make, and the 15-minute window would still be far shorter than the notice period.

## Consequences

- ~~In test mode a card debit can never complete. Test tokens expire at 23:59:59 IST the day after registration (about 22 hours), before step 2 is allowed.~~ _(Updated: #299)_ In test mode a card debit has never completed. Test tokens outlive the notice period after all, but every allowed debit on 29 November got HTTP 500 from Razorpay, with no payment made. Contract tests against Razorpay cover step 1, plus Razorpay refusing a debit made too early. The full flow runs on MockRail (with or without a notice period) and on RazorpayRail against a fake Razorpay API.
- A Payment can sit in `scheduled` for a day and a half, so `scheduled` means "booked", not "about to settle". It carries `debit_after`, and the reconciliation sweep leaves it alone until then.
- Only one worker may run the debit step. Razorpay takes no idempotency key, so "never debit twice" rests on checking the order before each debit, one Payment after another; two workers could both pass that check.
- A debit whose answer was lost is never stopped afterwards: before failing a Payment for a Revocation, the step asks the rail, and if a debit was made, the Payment settles as the rail reports.
- The re-check at step 2 holds the Mandate lock, but the rail call doesn't, so a Revocation landing during the debit call itself doesn't stop it. The window is one rail call long.
- Razorpay refuses a debit before the notice is delivered (`pre_debit_notification_failed`) and before 36 h 5 min (`input_validation_failed`, "Debit can be attempted 36 hours after..."). Both mean "not yet": the Payment stays scheduled and the debit is tried again, unless the notice failed for good (next point).
- _(Updated: #101)_ A notice can also fail for good: Razorpay marks the order's `notification.status` `failed`, with no reason, and refuses every debit on it with the same `pre_debit_notification_failed`. The #85 run saw this on a test token with many open notices. So before debiting, the rail reads the order and, if the notice failed, reports the charge failed with `RAIL_NOTICE_FAILED`. The Payment fails and its Decision is Voided, through the same transition as any rail report, instead of waiting until the token expires. A same-key retry of `POST /v1/payments` that asks the rail again can see the failure first; it goes through the same transition.
