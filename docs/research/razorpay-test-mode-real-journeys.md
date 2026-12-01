# Razorpay test mode: which demo journeys can be real

_2026-11-24, research from razorpay.com/docs. Checked against the shared test account on 2026-11-26 (#299): see "What #299 settled" (last rechecked 1 December), which wins where it disagrees with the sections below it._

The hosted demo runs on the mock rail. This note asks which steps of a journey could call real Razorpay **test mode** instead. Repo context: ADR-0012 (one shared test account), ADR-0013 (card recurring, Checkout-made tokens), ADR-0017 (debit 36 h 5 min after the notice) and ADR-0024 (refunds start in our API).

What the adapter calls today (`adapters/razorpay/rail.py`, `wizard.py`): `POST /customers`, `POST /orders` (registration order with a `token` object and `payment_capture: true`; Payment orders with `notification.token_id`), `GET /orders?receipt=`, `GET /orders/{id}`, `GET /orders/{id}/payments`, `POST /payments/create/recurring`, `POST /payments/{id}/refund` (`speed: normal`), `GET /payments/{id}/refunds`, `GET /customers/{id}/tokens/{id}`. Webhooks handled: `payment.captured`, `payment.failed`, `refund.processed`, `refund.failed`. It makes no dispute calls.

## Summary

| # | Question | Verdict | Why |
|---|---|---|---|
| 1a | Is the card registration payment a real charge that gets captured? | **Yes** (with `payment_capture: true`) | It's a ₹1 order payment. Orders' capture value wins over Dashboard settings, and anything left authorised is auto-refunded after 3 days. |
| 1b | Amount rules | **Yes, documented**: ₹1 for cards and UPI, ₹0 for eMandate | Card order minimum is 100 paise. Registration links must be ₹1. |
| 1c | Test cards for recurring | **Yes**: Visa 4718 6091 0820 4366 (domestic) | Docs say test card tokens last 3 days. We measured about 22 h (#75). |
| 1d | Registration without a browser | **No / Unclear** | Only Checkout or a registration link is documented. S2S JSON needs PCI-DSS, and recurring over S2S isn't documented. |
| 2 | Real refunds in test mode | **Yes for the API. Unclear for timing and webhooks** | Full and partial refunds of captured payments are documented, and the docs say to test refunds in test mode. Nothing says how fast `processed` arrives in test mode, or which `refund.*` events fire there. |
| 3 | Real disputes in test mode | **No (not documented)** | The fetch, accept and contest APIs, the Documents API and the `payment.dispute.*` events are documented. No page says how to create or simulate a dispute in test mode. |
| 4 | UPI Autopay later debit within minutes | **Unclear, the docs contradict each other** | One page says test mode doesn't enforce the 24 h notice window for UPI and debits run "much faster". The same page says UPI Autopay end-to-end testing needs a live account. `success@razorpay` is documented for one-time UPI only. |
| 5 | Another route to a fast later debit | **Partly**: Subscriptions' "Charge this now" (Dashboard only) | It simulates a later charge in test mode, but only from the Dashboard. For eMandate the debit takes up to T+2 working days, and nothing is said about test mode. |

## 1. Card recurring registration via Checkout

**The first payment is real, and captured if you ask for it.** The recurring overview says "The amount field is the first payment charge: ₹1 (100 paise) for UPI and Cards, ₹0 for eMandate" ([overview/integrate](https://razorpay.com/docs/payments/recurring-payments/overview/integrate.md)). "Capture values passed in the Orders API take precedence over the Payment Capture settings configured on the Dashboard" ([capture settings](https://razorpay.com/docs/payments/payments/capture-settings.md)). Our wizard sends `payment_capture: true` on the ₹1 order, so that payment should end `captured`. A payment left `authorized` "is auto-refunded if not `captured` within 3 days of creation" ([Refunds API](https://razorpay.com/docs/api/refunds.md)).
- The overview's refund advice reads oddly: "For auth payments (the ₹1 or ₹0 first payment), set `payment_capture` to manual if you want to avoid auto-refunding. Otherwise, the auth amount is auto-refunded back to the customer after the auto-capture window" ([overview/integrate](https://razorpay.com/docs/payments/recurring-payments/overview/integrate.md)). That conflicts with the capture-settings page, where manual capture is what leads to an auto-refund. Docs are contradictory here. Only a prototype settles what happens with `payment_capture: true`.

**Amount rules.**
- Card orders: "For cards, the minimum value is `100`". Registration links for cards must be ₹1 ([create authorisation transaction, cards](https://razorpay.com/docs/api/payments/recurring-payments/cards/create-authorization-transaction.md)).
- The token's `max_amount` has a minimum of 100. Debits above ₹15,000 (₹1,00,000 for eligible categories) need the customer's AFA. `expire_at` is mandatory on the Orders API. `frequency` is one of `weekly`, `monthly`, `yearly`, `as_presented` (same page).
- Nothing says whether a first charge above ₹1 is allowed on cards. For eMandate, "you can charge any amount to your customer as part of the authorisation transaction" ([eMandate, charge during registration](https://razorpay.com/docs/payments/recurring-payments/emandate/charge-customer-during-registration.md)). Nothing equivalent was found for cards.
- Create the order and the authorisation on the same day, before 11:59 pm ([cards authorisation](https://razorpay.com/docs/api/payments/recurring-payments/cards/create-authorization-transaction.md)).

**Test cards.** The Subscriptions table lists Visa 4718 6091 0820 4366 (domestic), and Mastercard 5104 0155 5555 5558 and 5104 0600 0000 0008 (international). Use any CVV and any future expiry date. Test-mode OTP: 4 to 10 digits succeeds, fewer than 4 fails. "In test mode, you can perform a subsequent debit only within 3 days of token creation, as card tokens are valid for 3 days only" ([test card details](https://razorpay.com/docs/payments/payments/test-card-details.md)). This disagrees with what we measured in #75 (23:59:59 IST the next day, about 22 h; ADR-0013).

**Registration without a browser.** The docs give two routes only: Standard Checkout ("can be created only using Razorpay APIs", which means the order and customer are made by API and the payment in Checkout) and a registration link that the Payer opens ([cards integrate](https://razorpay.com/docs/payments/recurring-payments/cards/integrate/)). The S2S integration page says "PCI-DSS certification is required for all entities seeking to store, process, and transmit cardholder data". It says S2S runs in test mode "against simulated banks, networks and NPCI", but it doesn't cover recurring ([S2S integration](https://razorpay.com/docs/payments/payment-gateway/s2s-integration.md)). Verdict: a Payer in a browser is required. A registration link can be sent by SMS or email, but someone still has to open it.

**36 h 5 min, confirmed by the docs.** "The TAT to create a debit if you send a pre-debit notification is 36 hours and 5 minutes". The error is `BAD_REQUEST_MANDATE_PROMISED_DEBIT_DATE_NOT_HONOURED` ([cards subsequent payments](https://razorpay.com/docs/api/payments/recurring-payments/cards/create-subsequent-payments.md)). That page has no test-mode exception, which matches ADR-0017.

## 2. Refunds

- **Full and partial: yes.** "Make full or partial refunds". Refunds work only on `captured` payments ([Refunds API](https://razorpay.com/docs/api/refunds.md)). Leave out `amount` for a full refund, or pass less for a partial one. Statuses are `pending`, `processed` (final) and `failed`. `receipt` must be unique per payment, and `notes` takes at most 15 pairs ([create normal refund](https://razorpay.com/docs/api/refunds/create-normal.md)). "You can issue multiple partial refunds, as long as their total does not exceed the captured payment amount" ([refunds](https://razorpay.com/docs/payments/refunds.md)).
- **Idempotency header exists.** `X-Refund-Idempotency` takes a key of at least 10 characters. A retry must send the same body, and you get 409 while the first request is still processing. India and Malaysia only ([create normal refund](https://razorpay.com/docs/api/refunds/create-normal.md)). The adapter doesn't send it today: it relies on `receipt` plus notes lookup (ADR-0024).
- **Test mode works.** The overview says "Test the refund flow end-to-end in test mode before launch" ([overview/integrate](https://razorpay.com/docs/payments/recurring-payments/overview/integrate.md)). Test and live "provide the same functionalities, except that real payments cannot be accepted in Test mode" ([test and live modes](https://razorpay.com/docs/payments/dashboard/test-live-modes.md)).
- **Time to `processed` in test mode: docs don't say.** Live normal refunds take 5–7 working days, and instant refunds are near-immediate ([refunds](https://razorpay.com/docs/payments/refunds.md)).
- **Webhooks.** The events are `refund.created`, `refund.processed`, `refund.failed` and `refund.speed_changed` ([refund webhooks](https://razorpay.com/docs/payments/refunds/subscribe-to-webhooks.md)). For test mode in general: "A Test mode webhook receives events for your test transactions" ([webhooks](https://razorpay.com/docs/webhooks.md)) and "Test events get triggered on a transaction done in the Test mode" ([validate and test](https://razorpay.com/docs/webhooks/validate-test.md)). No page lists which events fire in test mode, so whether the refund events do is unclear from the docs.

## 3. Disputes

- **APIs:** `GET /v1/disputes`, `GET /v1/disputes/:id` (with `expand[]=payment` or `transaction.settlement`), `POST /v1/disputes/:id/accept` and `PATCH /v1/disputes/:id/contest` ([Disputes API](https://razorpay.com/docs/api/disputes.md)). Contest takes `amount`, a `summary` of up to 1000 characters, and lists of document ids (`shipping_proof`, `billing_proof`, `proof_of_service`, `explanation_letter`, `others`, and more). `action` is `draft` (the default, status stays `open`) or `submit` (status goes to `under_review` and fires `payment.dispute.under_review`) ([contest](https://razorpay.com/docs/api/disputes/contest.md)). Evidence goes up through `POST /v1/documents` with purpose `dispute_evidence` ([documents](https://razorpay.com/docs/api/documents.md); purpose from the contest page).
- **Webhooks:** `payment.dispute.created`, `.won`, `.lost`, `.closed`, `.under_review` and `.action_required` ([dispute webhooks](https://razorpay.com/docs/webhooks/disputes.md)).
- **Phases and statuses:** the phases are fraud, retrieval, chargeback, pre-arbitration and arbitration. The statuses are open, under review, won, lost and closed ([about disputes](https://razorpay.com/docs/payments/disputes.md)).
- **Test mode: docs don't say how to get a dispute.** The about, dashboard, APIs and FAQ pages say nothing about creating or simulating a dispute in test mode ([about](https://razorpay.com/docs/payments/disputes.md), [dashboard](https://razorpay.com/docs/payments/disputes/dashboard.md), [APIs](https://razorpay.com/docs/payments/disputes/apis.md), [FAQs](https://razorpay.com/docs/payments/disputes/faqs.md)). The API pages only say you can try the endpoints from Postman with test keys. There is no documented create-dispute API, and no documented test trigger. The `payment.dispute.*` events in test mode are therefore undocumented too.

## 4. UPI Autopay in test mode

- **Live rules:** the pre-debit notice goes 24 h ahead, and "subsequent charges are initiated 25 hours after the Pre Debit notification is sent" ([UPI FAQs](https://razorpay.com/docs/payments/recurring-payments/upi/faqs.md)). In the decoupled flow (sending a `notification` object), you create the payment once "a minimum of 24 hours has passed since the PDN was sent". Without the object, Razorpay debits 25 h after delivery and retries 3 times. "NPCI allows only one successful debit on a token per billing cycle" ([UPI subsequent payments](https://razorpay.com/docs/api/payments/recurring-payments/upi/create-subsequent-payments.md)).
- **Test mode, contradictory:** the overview says "Test mode does not enforce the 24-hour Pre-Debit Notification window for UPI" and "Debits queue and execute much faster in test mode than they will in production". The same page also says "UPI Autopay end-to-end testing requires a live merchant account, since UPI test values are not available in test mode" ([overview/integrate](https://razorpay.com/docs/payments/recurring-payments/overview/integrate.md)).
- **Test VPAs:** `success@razorpay` and `failure@razorpay` are documented for one-time UPI only. The page doesn't mention Autopay. It also says a cancelled UPI payment in test mode counts as a success ([test UPI details](https://razorpay.com/docs/payments/payments/test-upi-details.md)).
- **Token expiry:** `expire_at` defaults to 10 years, with a maximum of 30 ([UPI authorisation](https://razorpay.com/docs/api/payments/recurring-payments/upi/create-authorization-transaction.md)). No test-mode expiry is documented.
- **No browserless registration:** only Checkout or a registration link is documented, and no UPI S2S create endpoint appears. UPI Collect is closed to new registrations from 28 Feb 2026, apart from listed exemptions (same page).

## 5. Other routes to "pays later, within minutes"

- **Subscriptions:** "In test mode, you can simulate these charges from the Dashboard using the Charge this now button". A test charge fires `subscription.charged`, or `subscription.activated` then `subscription.charged`. The same page says card tokens last 3 days in test mode ([test subscriptions](https://razorpay.com/docs/subscriptions/test-guide/)). It's a Dashboard button, and no API equivalent is documented. A Subscription is a fixed Plan schedule, not "the Agent picks an amount and a time".
- **eMandate / NACH:** the authorisation amount is ₹0 ([overview](https://razorpay.com/docs/payments/recurring-payments/overview/integrate.md)). The token is confirmed in real time for NPCI eNACH, ICICI and Axis, and T+1 for HDFC and SBI netbanking. Debits take up to T+2 working days, with ICICI real-time ([eMandate FAQs](https://razorpay.com/docs/payments/recurring-payments/emandate/faqs.md)). In test mode, creating a recurring payment returns `razorpay_payment_id`, `razorpay_order_id` and `razorpay_signature` ([eMandate subsequent payments](https://razorpay.com/docs/api/payments/recurring-payments/emandate/create-subsequent-payments.md)). No test-mode timing is documented.
- **UPI Reserve Pay:** no docs page on test mode was found (as ADR-0013 already says).

## Implications for real demo journeys

| Step | Feasible in test mode? | Notes |
|---|---|---|
| Real Consent via Checkout (card token) | **Yes** | It's what `adapters.razorpay.wizard` already does. It needs a browser and the test card, and the token dies about 22 h later. |
| Real capture | **Yes, but only of the ₹1 registration payment** | An Agent-initiated Payment (a later debit) never captures on card recurring in test mode (ADR-0017). One option is a journey that treats the registration charge itself as the captured payment. That doesn't fit our Payment model, where a Payment is one Decision's debit. |
| Real refund | **Likely, of the ₹1 registration payment** | The API supports it on any captured payment. How fast it reaches `processed` and whether webhooks fire are undocumented. Capped at ₹1. |
| Real dispute | **No** | There is no documented way to raise one in test mode. Keep disputes on the mock rail. |
| Real later debit within minutes | **No on cards. Unclear on UPI Autopay and eMandate** | The UPI test-mode claim ("PDN window not enforced") is the only lead, and the same page contradicts it. |

So the realistic "real" journey today is: real Checkout consent, then a real ₹1 capture, then a real refund. The Agent's own Payment, its later debit and any Dispute stay on the mock rail, or a hybrid: real token, mock debit.

## What #299 settled (2026-11-26, rechecked to 2026-12-01)

Measured by hand on the shared test account with the throwaway prototype on branch `prototype/299-razorpay-test-facts`. The raw numbers are in "Measured" below.

| Question | Answer | Evidence |
|---|---|---|
| One-time UPI through test Checkout | **Not through Checkout. Possible through S2S UPI collect, which Razorpay enabled on 26 Nov.** | Desktop test Checkout offers UPI as a QR code or Intent only, with no field for a UPI ID, so `success@razorpay` and `failure@razorpay` can't be entered there, and a test QR can't be paid. Razorpay support confirmed this is expected: UPI Collect, the flow `success@razorpay` belongs to, is sunset in Checkout in test and live mode under RBI/NPCI rules, and UPI can't otherwise be simulated in test mode. At 00:21 on 26 Nov the two other routes returned 404 (the "Measured" lines below): S2S UPI (`POST /v1/payments/create/upi`) and the QR Codes API (`POST /v1/payments/qr_codes`, which the `/bharatqr/pay/test` simulation needs). **Later on 26 Nov Razorpay enabled S2S UPI on the account** (other S2S methods would need a PCI DSS AOC). A probe on ₹10 test orders then found: collect with `success@razorpay` **captured in about 1 s**; collect with `failure@razorpay` **failed** (`BAD_REQUEST_ERROR`, `payment_failed`); intent returned a `upi://` link and **captured on its own, with no Payer step**, so it shows nothing. The QR Codes API is still waiting on Razorpay's eligibility review. |
| Card registration with `payment_capture: true` | **Captured.** | Both registration payments went `created` → `captured` 5–15 s after Checkout submitted. `payment.authorized` and `payment.captured` webhooks arrived signed, about 1 s after each event. **No auto-refund within 3 days:** the kept ₹1 registration payment (`pay_U4W387FAcrHrS1`, captured 26 Nov at 00:30 IST) still had 0 paise refunded on 27 Nov at 13:07, on 29 Nov at 01:16 and on 1 Dec at 00:01 IST, almost 5 days after capture. |
| Card registration above ₹1 | **Accepted.** | A ₹5 registration order was created, paid in Checkout and captured, and it registered a token like the ₹1 one. |
| Refund time to `processed` (normal speed) | **Seconds.** | Two normal refunds on a captured card payment reached `processed` 7 s and 9 s after creation. |
| `X-Refund-Idempotency` | **Honoured.** | Three identical calls with one key, about 2 s apart, all returned HTTP 200 with the same refund id. The payment holds that one refund. |
| `refund.created` / `refund.processed` webhooks | **Delivered, about 30 s after the event.** | Retest at 01:02: a normal refund created at 01:02:31. Both events were created at 01:02:36 and arrived signed at 01:03:04 and 01:03:08, about 30 s later. Payment events take about 1 s. In the first run (00:32), the webhook had been **edited** to a new URL. It delivered payment events but no refund events in ~3 minutes, though every event was ticked. For the retest a **new** webhook was added, with the same events ticked, and it delivered both. The Dashboard shows no delivery log, so the cause on Razorpay's side is unknown. **When setting up the hosted demo, create a new webhook rather than editing an existing one.** On the hosted demo the delay varies: a refund settled by webhook 36 s after it was made on 30 Nov, and 8m08s and 6m21s after on 1 Dec, when Razorpay already read `processed` for both at 10:14:15 UTC (#337). Later on 1 Dec a refund call went unanswered for over 10 s; at 13:53:27 UTC the payment's list held `rfnd_U6o0x4zykCYjJF` as `pending`; at 14:03:19 the list was empty and fetching it by id answered 400, yet the payment still read `amount_refunded` 50000, `refund_status` `partial`. No refund webhook came (#339). |
| Card token life | **Outlives the docs' 3 days and its own `expired_at`, which moved a month on. No end seen.** | At registration both tokens reported `expired_at` 2026-11-30 23:59:59 IST, about 4 days 23.5 h after registration. That's neither the docs' 3 days nor #75's 23:59:59 the next day. Their `recurring_details.status` is `confirmed`, but their top-level `status` is `failed`, with no error code. Our adapter reads only `expired_at`. On the 27 Nov 13:07 IST recheck, past #75's cutoff, every token still read `recurring_status` `confirmed` with the same `expired_at`. On the 29 Nov 01:16 IST recheck, 3 days 46 min after the kept token was registered and so past the docs' 3 days, all three tokens still read the same: `recurring_status` `confirmed`, top-level `status` `failed` (unchanged since registration), and `expired_at` 30 Nov 23:59:59 IST. That recheck was a manual run of the scheduled script, because the 01:13 task never ran. **On the 1 Dec 00:01 IST recheck, 72 s after that `expired_at`, all three tokens still read `recurring_status` `confirmed`, and `expired_at` had moved to 31 Dec 2026 23:59:59 IST.** Every value seen is a month end: #299 read 30 Nov, then 31 Dec, and #75's (about 22 hours ahead, read on 30 or 31 Oct) works out at 31 Oct. So `expired_at` looks like the end of the current month, not a life counted from registration (an inference from three readings; Razorpay documents neither). Nothing records #75's token actually dying: it too was a reading. Whether a debit on such a token works is still unproven (next row). |
| Card debit after a Pre-debit notice | **Unproven: Razorpay answers HTTP 500.** | With Charge at Will enabled, the debit on order `order_U5CSCtVWIBZBtk` (₹2, kept token, notice `delivered`, debit allowed from 29 Nov 06:04:19 IST) was tried 6 times on 29 Nov between 12:01 and 15:03 IST. Every call to `POST /v1/payments/create/recurring` returned HTTP 500 `SERVER_ERROR`, "We are facing some trouble completing your request at the moment. Please try again shortly." No payment was created: the order stays `attempted`, `amount_paid` 0, with no payments, though each call raised its `attempts` count (6). The token still read `confirmed`. Raised with Razorpay support on 29 Nov; no reply by 30 Nov. On 1 Dec Razorpay replied that it had checked and "made the necessary changes on the account", and asked for a retry. **Tried once on 1 Dec at 19:43 IST: still HTTP 500.** The order read `attempted`, `attempts` 7, `amount_paid` 0, with no payments. |
| Disputes in test mode | **None possible.** | `GET /v1/disputes` returns none. The test Disputes page lists none and offers no create or simulate option, and a captured test payment's page has no dispute action. |

**For PRD #298:**
- **Real one-time UPI, the PRD's only fully real journey, works through S2S UPI collect** (decided 26 Nov). The Payer types a UPI ID in the phone frame; it goes straight to Razorpay and isn't stored, and the Payment keeps it masked (#302, ADR-0034: the Rail token holds no address). `success@razorpay` captures in about 1 s and `failure@razorpay` fails, so both outcomes can be shown. Checkout's UPI screen can't be used (QR or Intent only), and S2S intent captures without any Payer step. Collect works in test mode; Razorpay says it is sunset for live Checkout, which doesn't matter while the hosted demo stays on test keys.
- **Real card mode works as planned up to the debit:** Checkout consent, the registration charge (₹1, or more) captured, and refunds that settle in seconds.
- **A real refund settles by Rail webhook in test mode, as the PRD planned,** about 30 s after it's made at best, and 6 to 8 minutes in two of three hosted runs (#337). Reconciliation remains the backstop, and on the Demo Tenant it asks after 30 s.
- **Disputes stay simulated.**
- **The real card debit is still unproven,** also after Razorpay said on 1 Dec that it had changed the account. The route block is gone, but the debit now fails with Razorpay's own HTTP 500. The first attempt, on 27 Nov at 13:07 IST (`POST /v1/payments/create/recurring`, order `order_U4WJGS5sCI3ElC`, ₹2, 36 h 5 min after a `delivered` notice, ADR-0017), was refused at the route: HTTP 400 `BAD_REQUEST_ERROR`, "The requested URL was not found on the server." **Razorpay support explained the cause (27 Nov):** Razorpay sells recurring payments as two products that can't both be on one account. *Subscriptions* bills on a fixed schedule. *Charge at Will* charges on demand, and `/payments/create/recurring` is its API. This account had Subscriptions, so the route was refused. An Agent-initiated Payment is a Charge at Will debit (ADR-0013), and nothing in AgentPay Guard uses Subscriptions. **Razorpay enabled Charge at Will on 27 Nov at about 18:00 IST.** A fresh notice went out at 17:59 (order `order_U5CSCtVWIBZBtk`, ₹2, on the kept token). Charging it at once was refused with `pre_debit_notification_failed`, the expected too-early answer rather than the 404, so the route is now open. Razorpay allowed that debit from 29 Nov at 06:04:19 IST. **Every attempt on 29 Nov, six between 12:01 and 15:03 IST, got HTTP 500 `SERVER_ERROR` ("try again shortly"), and no payment was made** (see the table). So it is still unknown whether a token registered before the switch stays chargeable, and whether a test-mode card debit can capture at all. Why the route answered `pre_debit_notification_failed` on 26 Nov, before the switch, is unexplained; Razorpay may have changed the account's products when it enabled S2S UPI between the two calls. ADR-0013's and ADR-0017's "a test-mode card debit can never complete" stands until a debit captures. **For the hosted demo's real card mode, the Razorpay account must have Charge at Will, not Subscriptions,** and the demo should keep saying the debit comes 36 h later, as the PRD already plans, rather than promising it captures.

<!-- measured:start -->
## Measured (#299, last updated 2026-11-29)

_Measured by hand against the shared Razorpay test account. Times are IST._

### One-time UPI through test Checkout

| Run | Measured | Final | Payment created → seen final | Webhooks (s after create) |
|---|---|---|---|---|
| success | 2026-11-25T23:48 | None | None s | none |
| failure | 2026-11-26T00:00 | None | None s | none |

Checkout's UPI screen: the upi page on razorpay checkout only shows a qr code, but doesn't allow me to enter a upi id. Nothing I do enables me to enter a upi id, the QR code is the only way to checkout via upi payment method

### Card registration order

| Label | Amount | Measured | Result | Token expired_at (at registration) |
|---|---|---|---|---|
| kept | 100 paise | 2026-11-26T00:29 | captured | 2026-11-30T23:59:59+05:30 |
| above1 | 500 paise | 2026-11-26T00:31 | captured | 2026-11-30T23:59:59+05:30 |
| hook | 100 paise | 2026-11-26T01:02 | captured | 2026-11-30T23:59:59+05:30 |

### Refunds

- `X-Refund-Idempotency`, three identical 100-paise calls on pay_U4W4HXN18TF3sB: HTTP 200 rfnd_U4W5YFjIq90Z1M, HTTP 200 rfnd_U4W5YFjIq90Z1M, HTTP 200 rfnd_U4W5YFjIq90Z1M. Refunds on the payment: 1 → honoured: **True**.
- rfnd_U4W5fC28l5edjT (on pay_U4W4HXN18TF3sB): pending seen +2.0 s, processed seen +7.0 s, processed seen +333.0 s; webhooks: none.
- rfnd_U4W5YFjIq90Z1M (on pay_U4W4HXN18TF3sB): processed seen +9.0 s, processed seen +340.0 s; webhooks: none.

### Later rechecks (auto-refund, token life)

- 2026-11-26T00:38 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-26T00:38 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-26T01:07 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-26T01:07 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-26T01:07 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-27T13:07 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-27T13:07 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-27T13:07 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T01:16 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T01:16 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T01:16 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T12:01 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T12:01 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T12:01 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T12:01 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T12:01 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T12:01 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T13:02 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T13:02 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T13:02 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T14:03 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T14:03 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T14:03 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T15:03 kept: payment captured, refunded 0 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T15:03 above1: payment refunded, refunded 500 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-11-29T15:03 hook: payment refunded, refunded 100 paise, token failed/confirmed, expired_at 2026-11-30T23:59:59+05:30.
- 2026-12-01T00:01 kept: refunded 0 paise, token failed/confirmed, expired_at 2026-12-31T23:59:59+05:30.
- 2026-12-01T00:01 above1: refunded 500 paise, token failed/confirmed, expired_at 2026-12-31T23:59:59+05:30.
- 2026-12-01T00:01 hook: refunded 100 paise, token failed/confirmed, expired_at 2026-12-31T23:59:59+05:30.
- Listened 2026-11-26T01:02 → 01:03 for `refund*` webhooks: 2 arrived.

### Card debit after a Pre-debit notice (kept token)

- 2026-11-26T00:45 notice on order_U4WJGS5sCI3ElC (200 paise): status created, payment_after 2026-11-27T12:50:43+05:30. Immediate debit: {'status': 400, 'code': 'BAD_REQUEST_ERROR', 'reason': 'pre_debit_notification_failed', 'description': 'The payment request failed as the pre-debit notification was not sent to the customer'}.
- Debit at 2026-11-27T13:07 (token {'status': 'failed', 'recurring_status': 'confirmed', 'created_at': '2026-11-26T00:30:26+05:30', 'expired_at': '2026-11-30T23:59:59+05:30'}): {'status': 400, 'code': 'BAD_REQUEST_ERROR', 'reason': None, 'description': 'The requested URL was not found on the server.'}; final None .
- 2026-11-27T17:59 notice on order_U5CSCtVWIBZBtk (200 paise): status created, payment_after 2026-11-29T06:04:19+05:30. Immediate debit: {'status': 400, 'code': 'BAD_REQUEST_ERROR', 'reason': 'pre_debit_notification_failed', 'description': 'The payment request failed as the pre-debit notification was not sent to the customer'}.

### Disputes

- 2026-11-26T00:15 `GET /disputes` returned 0 dispute(s).
- 2026-11-26T00:17 the disputes page opens. but there are no disputes created.
- 2026-11-26T00:17 no

### Other observations

- 2026-11-26T00:12 (upi_failure_ui) the refund page on razorpay checkout only shows a qr code, but doesn't allow me to enter a upi id. There was no option to enter the upi id anywhere
- 2026-11-26T00:21 (upi_s2s) POST /v1/payments/create/upi (collect with success@razorpay, and intent) on a fresh test order: 404 'The requested URL was not found on the server' — S2S UPI isn't enabled on this account.
- 2026-11-26T00:21 (upi_qr_codes) POST /v1/payments/qr_codes (type upi_qr): 404, so the QR Codes API (and its /bharatqr/pay/test simulation) isn't enabled on this account either.
- 2026-11-26T00:21 (card_customer_name) First card run failed before any order: POST /customers refuses a name containing '#' (400 input_validation_failed, 'The name format is invalid'). Prototype bug, fixed.

Webhooks received: 8, unsigned or bad signature: 0.
<!-- measured:end -->

## Open questions to settle with a prototype

_Answered by #299 where marked; see "What #299 settled"._

1. With `payment_capture: true` on the card registration order, does the ₹1 payment end `captured` in test mode, and does it ever auto-refund? **Captured: yes. Auto-refund: none in almost 5 days (nothing refunded on 1 Dec at 00:01 IST).**
2. Is a card registration order above ₹1 accepted? **Yes (₹5).**
3. How long does a test-mode normal refund take to reach `processed`? Do `refund.created` and `refund.processed` arrive at the test webhook? Is `X-Refund-Idempotency` honoured in test mode? **7–9 s; both arrive, about 30 s after the event; honoured.**
4. Does the test Dashboard offer any way to raise a dispute on a test payment? (Check the Disputes tab in test mode, or ask Razorpay support.) **No.**
5. UPI Autopay in test mode: can a mandate be registered with `success@razorpay` at all, and how soon after the notice does the decoupled `payment_after` debit go through?
6. Is a card token's test-mode life 3 days (the docs) or until 23:59:59 IST the next day (our #75 measurement)? Re-measure once. **Neither. Still `confirmed` on 1 Dec, past its `expired_at` of 30 Nov, which then read 31 Dec 23:59:59 IST: it looks like the end of the current month.**
7. eMandate in test mode: how soon after registration is the token `confirmed`, and how soon does a debit settle?
8. Can this account take a one-time UPI payment in test mode at all, through S2S UPI or QR Codes once Razorpay enables them? (Ask Razorpay support.) **Yes, through S2S UPI collect, enabled on 26 Nov: `success@razorpay` captures in about 1 s. The QR Codes API is still under review.**
9. If tokens now outlive 36 h 5 min, does a real test-mode card debit complete? **Unproven.** The first attempt hit the Subscriptions-only route block. Razorpay enabled Charge at Will on 27 Nov, and every attempt on 29 Nov (6, from 12:01 to 15:03 IST) got HTTP 500 `SERVER_ERROR` with no payment made. Raised with Razorpay support; a retry needs a fresh token and notice, 36 h 5 min apart.
