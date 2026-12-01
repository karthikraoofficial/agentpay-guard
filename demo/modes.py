"""Payment modes (#305): a Scenario as it plays in one of them, and why it can't in another.

The files in demo/scenarios/ tell one story each. In a UPI mode the story is the same, plus
Asha's approval after every Payment, because on one-time UPI the Agent can't pay without her
(ADR-0034). Nothing before a Payment changes, so neither does a Decision.

The web app greys a mode out with the reason in `demo/mode-reasons.json`, generated from
`why_not` by `python -m demo.scenario --write-schema`."""

import json

from demo.scenario import (
    ONE_TIME_UPI,
    UPI_MODES,
    AgentStep,
    ChatLine,
    HumanStep,
    PaymentMode,
    Scenario,
    Step,
    catalogue,
)
from demo.scenario import SCHEMA as _SCHEMA

MODE_REASONS = _SCHEMA.with_name("mode-reasons.json")
MODES: tuple[PaymentMode, ...] = ("simulated_card", "simulated_upi", "real_card", "real_upi")
_APPROVAL = [
    ChatLine(speaker="shopbot", text="On UPI you approve every payment: please check your phone."),
    ChatLine(speaker="asha", text="Approving it now."),
]


def why_not(scenario: Scenario, mode: PaymentMode) -> str | None:
    """Why the Scenario can't be played in `mode`, in one line; None if it can."""
    if mode in scenario.payment_modes:
        return None
    if scenario.real_card:
        return "This journey is about a real card."
    if scenario.about_upi:
        return _other_upi(scenario, mode)
    if scenario.disputes:
        real = mode in ("real_card", "real_upi")
        return "Disputes: simulated only." if real else "Disputes: simulated card only."
    if not scenario.pays:
        return "No payment is made here, so the mode would change nothing."
    if scenario.demo_controls:
        return "Demo controls: simulated card only."
    if scenario.scripted_card:
        return "The bank's answer is scripted: simulated card only."
    if mode != "simulated_upi" and scenario.setup.history:
        return "Earlier payments are set up: simulated only."
    if mode == "real_card":
        return "A real card isn't debited for 36 hours: see F11."
    return "Written for a simulated card payment."


def _other_upi(scenario: Scenario, mode: PaymentMode) -> str:
    if mode not in UPI_MODES:
        return "This journey is about UPI."
    if scenario.expected.payment_status == "failed":
        return "This journey is about a real UPI decline."
    if mode == "real_upi":
        return "The same journey on real UPI is F12."
    return "The same journey on simulated UPI is F10."


def in_mode(scenario: Scenario, mode: PaymentMode) -> Scenario:
    """The Scenario as it plays in `mode`, one it declares: ValueError if it doesn't."""
    reason = why_not(scenario, mode)
    if reason is not None:
        raise ValueError(f"Scenario {scenario.id} can't be played in {mode}: {reason}")
    played = scenario.model_dump() | {"payment_modes": [mode]}
    if mode in UPI_MODES and not scenario.about_upi:
        steps: list[Step] = []
        for step in scenario.steps:
            steps.append(step)
            if isinstance(step, AgentStep) and step.tool == "create_payment":
                steps.append(HumanStep(actor="payer", action="approve_upi", chat=_APPROVAL))
        played["steps"] = [step.model_dump() for step in steps]
        if mode == "simulated_upi":
            played["setup"]["card"] = ONE_TIME_UPI
    # Validated again, so a Scenario in a mode keeps every rule a file does.
    return Scenario.model_validate(played)


def mode_reasons_text() -> str:
    """For each Scenario, the modes it can't be played in, each with its reason."""
    reasons = {
        id_: {mode: why for mode in MODES if (why := why_not(scenario, mode)) is not None}
        for id_, scenario in catalogue().items()
    }
    return json.dumps(reasons, indent=2, sort_keys=True) + "\n"
