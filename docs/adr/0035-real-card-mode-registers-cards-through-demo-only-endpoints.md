# Real card mode registers cards through demo-only endpoints

PRD #298's real card mode (#301) needs a card registered in Razorpay's test Checkout during a demo run: a Razorpay customer and a ₹1 order, made with the Razorpay key secret, before the Mandate is granted. Until now only a hand-run script did that (`adapters.razorpay.wizard`). We put it in **the API, as endpoints for the Demo Tenant only** (`POST /v1/demo/card-registrations`, `GET /v1/demo/card-registrations/{id}`), behind a port (`CardCheckout`). The Demo runner asks for one, the visitor pays in Checkout, and the run grants its Mandate with the Rail token the API reads back from Razorpay.

- **No table.** A registration is its Razorpay order, whose notes carry our Tenant id and a registration mark. The API reads it back from Razorpay and refuses an order that isn't both the Tenant's and a registration. The browser is never believed: a card counts as registered only when Razorpay says its payment was captured and names a token.
- **The ₹1 is Razorpay's charge, not a Payment.** No Decision allowed it and the Guard records nothing of it. Its order has no Payment id in its notes, so its Rail webhooks match no Payment. The demo shows it, labelled as what it is, and we don't refund it.
- **The Checkout rule of ADR-0013 holds:** the Payer makes the token on Razorpay's own page. No card detail reaches our servers or our page.
- **The order id comes from Razorpay too,** through `GET /v1/demo/payments/{id}/rail-order`. A Payment doesn't store it, and Razorpay's order search finds a new order about 25 s after it is made, so a run waits for it.
- **A real card run's Mandate lasts one day.** A Mandate with time left would have the worker debit the card 36 h 5 min later (ADR-0017). In #299 that debit got HTTP 500 every time. After one, the order counts an attempt, so `RazorpayRail.debit` takes it as debited already and never tries again: the Payment would stay scheduled, and the unsettled alert (ADR-0026) would keep firing. The existing check before a debit stops it instead: the Payment fails with `MANDATE_EXPIRED` and its Decision is Voided. The demo says so.

We considered a general `POST /v1/card-registrations` for every Tenant. A real product needs one, but with its own table, ADR and live-mode rules, which the demo doesn't. We also considered giving the Demo runner the Razorpay keys. It is the public-facing process and holds only the Demo Tenant's two keys (ADR-0031), and the port keeps the vendor in `adapters/`.

## Consequences

- **Real modes need Demo controls on.** The endpoints are mounted with them, for the same Tenant, and answer 404 when the deployment doesn't reach Razorpay. `GET /v1/demo/status` reports `real_card`, and the Demo runner offers real card Scenarios only when it is true.
- **Real runs are limited harder than simulated ones:** 3 an hour from one client IP and 20 an hour overall (settings). Past either the runner answers 429 `TOO_MANY_REAL_RUNS`. The counts are in memory, so a restart clears them.
- **Every visitor's card belongs to one Razorpay customer,** the demo's Asha. Test cards only.
- **A retry after a lost answer finds the order by its receipt.** Inside the search's lag it can make a second order, which nobody pays.
- **A scheduled Payment from a demo run is kept for about 36 h,** then failed and Voided by the worker.
- **The card debit on Razorpay stays unproven.** Retrying or failing a debit that got a 5xx is left to its own ticket. _(Updated: #331)_ It is neither retried nor failed on a guess (ADR-0017).

## Amendment: real UPI mode (#304)

Real UPI mode follows the same rule: the API, not the Demo runner, talks to Razorpay.

- **`POST /v1/demo/upi-tokens`** answers a one-time UPI Rail token, for the Demo Tenant only. It creates or finds the demo's one Razorpay customer, whose email and contact a collect needs, and the token holds no UPI address (ADR-0034). There is no table.
- **Only Razorpay's test addresses are sent.** A visitor can type anything in the phone frame, and the collect would pass it to Razorpay. A real UPI run refuses any address but `success@razorpay` and `failure@razorpay`, in the step engine, before the API is called, so a person's own address never leaves the Demo runner. The API's `upi-collect` is unchanged: a Tenant's own app sends its Payer's address.
- **`GET /v1/demo/status` reports `real_upi`** as it does `real_card`, whenever the deployment reaches Razorpay. Nothing tells us whether the account has S2S UPI, so without it the collect fails and the Payment with it.
- **Both real modes share one hourly limit,** since it protects one Razorpay test account.
- **A journey answered the other way ends early.** When a one-time UPI Payment settles other than as the Scenario expects (declined in F10 or F12, approved in F13), the run finishes at it and names that as its one mismatch, on either rail, instead of failing at a later step.
