# A Payment mode changes how a Scenario is paid, never what is decided

The `/demo` picker (#305, PRD #298) lets a visitor play a journey by card or one-time UPI, simulated or on Razorpay's test mode. On UPI the Payer approves every Payment (ADR-0034), so a journey written for a card needs a step its file doesn't have. We keep **one story per file, and derive the Scenario as played in a mode** (`demo/modes.py`): the same setup and steps, with Asha's approval added after each Payment, and only the Rail token different. The steps a run plays can therefore be more than the file lists, and the Demo runner answers how many.

- **A Scenario declares its modes.** The first is how it plays unless the visitor picks another. A mode that isn't declared is refused by the Demo runner and the CLI, and greyed out on the page, with one reason from one rule. The web build reads those reasons from a generated, committed file.
- **Few journeys have more than one mode.** Those with Disputes, Demo controls, a scripted bank answer or no Payment stay on a simulated card, and so does real card, which is F11's alone: its debit waits 36 hours. Earlier payments rule out a real mode, as each would be a real order. The Scenario format refuses what can't be played.
- **The mode can't reach policy.** Nothing before a Payment changes, and CI compares each Decision's Outcome, Reason codes, Policy pack and Rule results across a Scenario's modes.

We considered writing each mode's steps in the file. That repeats the story up to three times, and the copies would drift, which is what the picker must not show.
