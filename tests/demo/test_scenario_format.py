"""The Scenario file format (#273): one model, one committed schema, one catalogue."""

import json
from pathlib import Path
from typing import get_args

import pytest

from demo.modes import MODE_REASONS, in_mode, mode_reasons_text, why_not
from demo.scenario import SCHEMA, AgentTool, PaymentMode, Scenario, catalogue, schema_text
from guard_mcp.tools import TOOLS


def test_the_committed_schema_is_the_models() -> None:
    assert SCHEMA.read_text(encoding="utf-8") == schema_text(), (
        "demo/scenario.schema.json is stale: run `uv run python -m demo.scenario --write-schema`"
    )


def test_agent_steps_name_exactly_the_tools_guard_mcp_publishes() -> None:
    assert set(get_args(AgentTool)) == {tool.name for tool in TOOLS}


def test_a_file_must_be_named_after_its_scenario(tmp_path: Path) -> None:
    a1 = json.loads(Path("demo/scenarios/A1.json").read_text(encoding="utf-8"))
    (tmp_path / "A2.json").write_text(json.dumps(a1), encoding="utf-8")

    with pytest.raises(ValueError, match=r"name it A1.json"):
        catalogue(tmp_path)


def test_a_mandate_cant_both_start_later_and_have_expired(tmp_path: Path) -> None:
    b9 = json.loads(Path("demo/scenarios/B9.json").read_text(encoding="utf-8"))
    b9["setup"]["mandate"]["expired_days_ago"] = 1
    (tmp_path / "B9.json").write_text(json.dumps(b9), encoding="utf-8")

    with pytest.raises(ValueError, match="start later and have expired"):
        catalogue(tmp_path)


def test_an_agent_step_acts_only_as_an_agent_an_earlier_step_registered(tmp_path: Path) -> None:
    b6 = json.loads(Path("demo/scenarios/B6.json").read_text(encoding="utf-8"))
    b6["steps"][1]["as_agent"] = "Rogue"
    (tmp_path / "B6.json").write_text(json.dumps(b6), encoding="utf-8")

    with pytest.raises(ValueError, match="Rogue"):
        catalogue(tmp_path)


def test_money_in_a_scenario_is_integer_minor_units(tmp_path: Path) -> None:
    a1 = json.loads(Path("demo/scenarios/A1.json").read_text(encoding="utf-8"))
    a1["steps"][0]["amount"] = {"minor": 1250.0, "currency": "INR"}
    (tmp_path / "A1.json").write_text(json.dumps(a1), encoding="utf-8")

    with pytest.raises(ValueError, match="minor"):
        catalogue(tmp_path)


def test_a_scripted_intent_reply_is_one_verdict(tmp_path: Path) -> None:
    d1 = json.loads(Path("demo/scenarios/D1.json").read_text(encoding="utf-8"))
    d1["model_replies"] = [{"job": "intent_check", "reply": {"verdict": "probably"}}]
    (tmp_path / "D1.json").write_text(json.dumps(d1), encoding="utf-8")

    with pytest.raises(ValueError, match="verdict"):
        catalogue(tmp_path)


def test_each_intent_check_that_reaches_the_model_has_one_scripted_reply(tmp_path: Path) -> None:
    d1 = json.loads(Path("demo/scenarios/D1.json").read_text(encoding="utf-8"))
    d1["model_replies"] = []
    (tmp_path / "D1.json").write_text(json.dumps(d1), encoding="utf-8")

    with pytest.raises(ValueError, match=r"1 Intent check step.* 0 scripted"):
        catalogue(tmp_path)


def test_scripted_verdicts_skip_a_check_made_with_the_ai_off() -> None:
    scenarios = catalogue()

    assert scenarios["D5"].scripted_verdicts() == {}
    assert scenarios["D2"].scripted_verdicts() == {0: "mismatch"}
    assert scenarios["D6"].scripted_verdicts() == {0: "match"}


def test_a_cart_check_scripted_to_match_doesnt_lean_on_the_payers_history() -> None:
    # The live model can't see what "the usual" was, so it answers unknown (as the
    # Intent eval's ambiguous-same-as-last case expects) and the hosted run differs.
    vague = ("usual", "last time")
    leaning = [
        (scenario.id, step.instruction)
        for scenario in catalogue().values()
        for index, verdict in scenario.scripted_verdicts().items()
        if verdict == "match"
        and (step := scenario.steps[index]).instruction
        and any(word in step.instruction.lower() for word in vague)
    ]

    assert leaning == []


def test_a_reviewer_does_only_what_the_dispute_viewer_offers(tmp_path: Path) -> None:
    g1 = json.loads(Path("demo/scenarios/G1.json").read_text(encoding="utf-8"))
    reviewer = next(step for step in g1["steps"] if step["actor"] == "reviewer")
    reviewer["action"] = "approve"
    (tmp_path / "G1.json").write_text(json.dumps(g1), encoding="utf-8")

    with pytest.raises(ValueError, match="a reviewer step's action is one of"):
        catalogue(tmp_path)


def test_only_a_write_is_resent(tmp_path: Path) -> None:
    a1 = json.loads(Path("demo/scenarios/A1.json").read_text(encoding="utf-8"))
    a1["steps"].append({"actor": "agent", "tool": "get_decision", "sends": 2})
    (tmp_path / "A1.json").write_text(json.dumps(a1), encoding="utf-8")

    with pytest.raises(ValueError, match="only a tool that takes an idempotency key"):
        catalogue(tmp_path)


def test_only_a_read_waits(tmp_path: Path) -> None:
    g10 = json.loads(Path("demo/scenarios/G10.json").read_text(encoding="utf-8"))
    g10["steps"][-1]["until_status"] = ["withdrawn"]
    (tmp_path / "G10.json").write_text(json.dumps(g10), encoding="utf-8")

    with pytest.raises(ValueError, match="only a GET route can wait"):
        catalogue(tmp_path)


def test_only_a_decision_step_expects_an_outcome(tmp_path: Path) -> None:
    f2 = json.loads(Path("demo/scenarios/F2.json").read_text(encoding="utf-8"))
    f2["steps"][1]["expect_outcome"] = "allow"  # create_payment makes no Decision
    (tmp_path / "F2.json").write_text(json.dumps(f2), encoding="utf-8")

    with pytest.raises(ValueError, match="only a request_decision step expects an outcome"):
        catalogue(tmp_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("demo_controls", ["expire_notice"]),
        ("history", [{"amount": {"minor": 100, "currency": "INR"}}]),
    ],
)
def test_a_real_card_scenario_has_no_demo_controls_or_history(
    tmp_path: Path, field: str, value: object
) -> None:
    f11 = json.loads(Path("demo/scenarios/F11.json").read_text(encoding="utf-8"))
    (f11["setup"] if field == "history" else f11)[field] = value
    (tmp_path / "F11.json").write_text(json.dumps(f11), encoding="utf-8")

    with pytest.raises(ValueError, match="real_card"):
        catalogue(tmp_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("demo_controls", ["expire_payment_window"]),
        ("history", [{"amount": {"minor": 100, "currency": "INR"}}]),
        ("card", "token_mock_upi"),
    ],
)
def test_a_real_upi_scenario_has_nothing_of_the_mock_rails(
    tmp_path: Path, field: str, value: object
) -> None:
    f12 = json.loads(Path("demo/scenarios/F12.json").read_text(encoding="utf-8"))
    (f12 if field == "demo_controls" else f12["setup"])[field] = value
    (tmp_path / "F12.json").write_text(json.dumps(f12), encoding="utf-8")

    with pytest.raises(ValueError, match="real"):
        catalogue(tmp_path)


# --- Payment modes (#305) --------------------------------------------------------------

MODES: tuple[PaymentMode, ...] = get_args(PaymentMode)
MORE_MODES = {
    "A2": ["simulated_card", "simulated_upi"],
    **{
        id_: ["simulated_card", "simulated_upi", "real_upi"]
        for id_ in ("C1", "C4", "E6", "F1", "F3", "H1")
    },
    "F10": ["simulated_upi"],
    "F11": ["real_card"],
    "F12": ["real_upi"],
    "F13": ["real_upi"],
}


def edited(scenario_id: str, **changes: object) -> Scenario:
    raw = json.loads(Path(f"demo/scenarios/{scenario_id}.json").read_text(encoding="utf-8"))
    return Scenario.model_validate(raw | changes)


def test_each_scenario_declares_its_payment_modes() -> None:
    declared = {id_: s.payment_modes for id_, s in catalogue().items()}

    assert declared == {id_: MORE_MODES.get(id_, ["simulated_card"]) for id_ in declared}


def test_a_mode_is_greyed_out_with_a_one_line_reason_exactly_when_it_isnt_declared() -> None:
    for scenario in catalogue().values():
        for mode in MODES:
            reason = why_not(scenario, mode)
            assert (reason is None) == (mode in scenario.payment_modes), (scenario.id, mode)
            assert reason is None or (len(reason) <= 80 and "\n" not in reason), reason


@pytest.mark.parametrize(
    ("scenario_id", "mode", "reason"),
    [
        ("G1", "real_upi", "Disputes: simulated only."),
        ("G1", "real_card", "Disputes: simulated only."),
        ("G1", "simulated_upi", "Disputes: simulated card only."),
        ("B1", "simulated_upi", "No payment is made here, so the mode would change nothing."),
        ("B1", "real_upi", "No payment is made here, so the mode would change nothing."),
        ("F4", "real_upi", "Demo controls: simulated card only."),
        ("F6", "real_card", "The bank's answer is scripted: simulated card only."),
        ("A2", "real_upi", "Earlier payments are set up: simulated only."),
        ("F1", "real_card", "A real card isn't debited for 36 hours: see F11."),
        ("F2", "simulated_upi", "Written for a simulated card payment."),
        ("F10", "simulated_card", "This journey is about UPI."),
        ("F10", "real_upi", "The same journey on real UPI is F12."),
        ("F12", "simulated_upi", "The same journey on simulated UPI is F10."),
        ("F13", "simulated_upi", "This journey is about a real UPI decline."),
        ("F11", "simulated_card", "This journey is about a real card."),
        ("F11", "real_upi", "This journey is about a real card."),
    ],
)
def test_the_reason_a_mode_is_greyed_out(scenario_id: str, mode: PaymentMode, reason: str) -> None:
    assert why_not(catalogue()[scenario_id], mode) == reason


def test_the_committed_reasons_are_the_rules() -> None:
    assert MODE_REASONS.read_text(encoding="utf-8") == mode_reasons_text(), (
        "demo/mode-reasons.json is stale: run `uv run python -m demo.scenario --write-schema`"
    )


def test_in_a_upi_mode_asha_approves_each_payment_just_after_it_is_made() -> None:
    h1 = catalogue()["H1"]

    for mode in ("simulated_upi", "real_upi"):
        played = in_mode(h1, mode)
        assert played.payment_modes == [mode]
        steps = [s.model_dump() for s in played.steps]
        assert [s.get("action") for s in steps][:4] == [None, None, "approve_upi", None]
        assert [s for s in steps if s.get("action") != "approve_upi"] == [
            s.model_dump() for s in h1.steps
        ]
        assert steps[2]["chat"]
        assert played.expected == h1.expected


def test_a_journey_about_upi_gets_no_second_approval() -> None:
    f12 = catalogue()["F12"]

    assert in_mode(f12, "real_upi") == f12


def test_scripted_verdicts_still_name_their_cart_check_in_a_upi_mode() -> None:
    a2 = in_mode(catalogue()["A2"], "simulated_upi")

    assert list(a2.scripted_verdicts()) == [0]


def test_a_mode_the_scenario_does_not_declare_cant_be_played() -> None:
    with pytest.raises(ValueError, match="simulated card only"):
        in_mode(catalogue()["F4"], "real_upi")


@pytest.mark.parametrize("mode", MODES)
def test_a_scenario_in_a_declared_mode_keeps_its_rules(mode: PaymentMode) -> None:
    for scenario in catalogue().values():
        if mode in scenario.payment_modes:
            played = in_mode(scenario, mode)
            assert played.mode == mode
            assert Scenario.model_validate(played.model_dump()) == played


@pytest.mark.parametrize("modes", [[], ["simulated_card", "simulated_card"], ["simulated"]])
def test_modes_are_named_once_each(modes: list[str]) -> None:
    with pytest.raises(ValueError, match="payment_modes"):
        edited("F1", payment_modes=modes)


@pytest.mark.parametrize(
    ("scenario_id", "modes", "why"),
    [
        ("A2", ["simulated_card", "real_upi"], "history"),
        ("F4", ["simulated_card", "real_upi"], "demo_controls"),
        ("F4", ["simulated_card", "simulated_upi"], "demo_controls"),
        ("F6", ["simulated_card", "simulated_upi"], "mock card"),
        ("G1", ["simulated_card", "simulated_upi"], "Dispute"),
        ("G10", ["simulated_card", "real_upi"], "Dispute"),
        ("G10", ["simulated_card", "simulated_upi"], "Dispute"),
        ("B1", ["simulated_card", "simulated_upi"], "no Payment"),
        ("F10", ["simulated_card"], "UPI"),
        ("F10", ["simulated_card", "simulated_upi"], "UPI"),
        ("F1", ["simulated_card", "real_card"], "real_card"),
        # Each of these breaks one rule only.
        ("F12", ["real_upi", "simulated_upi"], "one UPI mode"),
        ("F12", ["simulated_card"], "one UPI mode"),
        ("F12", ["simulated_upi"], "goes with simulated_upi"),
    ],
)
def test_a_mode_a_journey_cant_play_is_refused(
    scenario_id: str, modes: list[str], why: str
) -> None:
    with pytest.raises(ValueError, match=why):
        edited(scenario_id, payment_modes=modes)
