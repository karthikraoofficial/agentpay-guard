"""Every Scenario file in the catalogue, run through the step engine against the in-process
app, ends with its expected result (#273). This is the one place a journey is proven.

Each time a run waits, the test plays the worker and the people, as the demo CLI tests do.
"""

import json
from datetime import timedelta

import pytest
from pydantic import SecretStr

from adapters.razorpay.rail import RazorpayRail
from core.debits import run_debit_step
from core.domain.decisions import DecisionId
from core.domain.payments import PaymentId
from core.ports import ModelSpendCapReached
from demo.__main__ import main, run_scenario
from demo.engine import Card, Run, play
from demo.modes import in_mode
from demo.scenario import Scenario, catalogue
from tests.adapters.fake_razorpay import FakeRazorpay
from tests.adapters.test_razorpay_rail import KEY_ID, KEY_SECRET
from tests.api.conftest import Api
from tests.conftest import make_settings
from tests.demo.conftest import clients
from tests.demo.operator import InboxSender, Operator, demo_keys, webhook_inbox

pytestmark = pytest.mark.anyio

# Every Scenario in every Payment mode it declares (#305).
SCENARIOS = [in_mode(s, mode) for s in catalogue().values() for mode in s.payment_modes]


def script_the_model(api: Api, scenario: Scenario) -> None:
    """The fake model gateway answers each Intent check with the Scenario's scripted
    verdict, so CI makes no paid call."""
    api.gateway.script.extend(v.upper() for v in scenario.scripted_verdicts().values())


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[f"{s.id}-{s.mode}" for s in SCENARIOS])
async def test_each_scenario_ends_with_its_expected_result(
    api: Api, razorpay: FakeRazorpay, scenario: Scenario
) -> None:
    # A real Scenario plays against the fake Razorpay: the operator pays in its Checkout and
    # sends its signed webhooks.
    real = razorpay if scenario.real else None
    keys = demo_keys(api, real)
    # The Demo Tenant's webhooks go to a receiver, as on the hosted demo (H8).
    inbox = webhook_inbox(api, keys[1])
    operator = Operator(api, [], InboxSender(inbox), real)
    script_the_model(api, scenario)
    async with clients(api, keys) as (agent, tenant):
        # In CI the engine plays Asha; on the demo page a visitor does.
        run = Run(
            scenario, agent=agent, tenant=tenant, now=api.clock.now, people="engine", inbox=inbox
        )

        cards = await play(run, wait=operator.wait, patience=20)

    assert cards[-1].finished
    assert cards[-1].mismatches == []


async def test_a1_shows_the_decision_and_its_audit_record(api: Api, keys: tuple[str, str]) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["A1"], agent=agent, tenant=tenant, now=api.clock.now)

        cards = await play(run, wait=operator.wait, patience=20)

    decided = next(card for card in cards if card.call and card.call.name == "request_decision")
    assert decided.actor == "agent"
    assert decided.decision is not None
    assert decided.decision.outcome == "allow"
    assert decided.decision.reason_codes == []
    assert decided.decision.audit_record_id.startswith("aud")
    assert decided.decision.policy_pack.startswith("default@")
    assert [line.speaker for line in decided.chat] == ["asha", "shopbot"]


async def test_the_cli_prints_a_scenario_as_it_plays(api: Api, keys: tuple[str, str]) -> None:
    out: list[str] = []
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["A1"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=operator.wait,
            now=api.clock.now,
            patience=20,
        )

    text = "\n".join(out)
    assert code == 0
    assert "Scenario A1: A normal grocery top-up" in text
    assert "Asha: Reorder my usual milk and bread, please." in text
    assert "request_decision: allow" in text
    assert "As expected." in text
    assert keys[0] not in text and keys[1] not in text


async def test_the_cli_answers_a_upi_step_with_the_test_address(
    api: Api, keys: tuple[str, str]
) -> None:
    """No phone frame in a terminal: a visitor's UPI Payer step is answered at once."""
    out: list[str] = []
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["F10"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=operator.wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0
    assert "Asha answers on UPI with the test address asha@okdemo" in "\n".join(out)


def test_the_cli_refuses_an_unknown_scenario(capsys: pytest.CaptureFixture[str]) -> None:
    keys = {"demo_agent_key": "apg_test_a", "demo_tenant_key": "apg_test_b"}

    code = main(["--base-url", "http://localhost:8000", "--scenario", "Z9"], make_settings(**keys))

    assert code == 2
    assert "No Scenario Z9" in capsys.readouterr().err


def test_the_cli_refuses_h8_which_needs_the_demo_runners_receiver(
    capsys: pytest.CaptureFixture[str],
) -> None:
    keys = {"demo_agent_key": "apg_test_a", "demo_tenant_key": "apg_test_b"}

    code = main(["--base-url", "http://localhost:8000", "--scenario", "H8"], make_settings(**keys))

    assert code == 2
    assert "H8 shows Tenant webhooks" in capsys.readouterr().err


async def test_e6_a_double_tap_records_one_approval(api: Api, keys: tuple[str, str]) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["E6"], agent=agent, tenant=tenant, now=api.clock.now, people="engine")

        cards = await play(run, wait=operator.wait, patience=20)

    tapped = next(card for card in cards if card.actor == "payer")
    assert tapped.consent is not None and tapped.consent.status == "approved"
    assert tapped.call is not None and tapped.call.response["taps"] == 2
    assert tapped.call.response["distinct_answers"] == 1


async def test_f3_a_resent_payment_request_makes_one_payment(
    api: Api, keys: tuple[str, str]
) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["F3"], agent=agent, tenant=tenant, now=api.clock.now, people="engine")

        cards = await play(run, wait=operator.wait, patience=20)

    paid = next(card for card in cards if card.call and card.call.name == "create_payment")
    assert paid.call is not None and paid.call.response["sends"] == 2
    assert paid.call.response["distinct_answers"] == 1
    payment_id = paid.call.response["answer"]["payment_id"]
    assert payment_id.startswith("pmt_")
    read = cards[-1].call
    assert read is not None and read.response["payment_id"] == payment_id
    assert cards[-1].mismatches == []


async def test_the_cli_prints_a_resent_calls_one_answer(api: Api, keys: tuple[str, str]) -> None:
    out: list[str] = []
    operator = Operator(api, out)
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["F3"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=operator.wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0
    assert any(
        line.startswith("  - create_payment: pmt_")
        and line.endswith("scheduled (sent 2 times, 1 distinct answer)")
        for line in out
    ), "\n".join(out)


async def test_b6_asks_as_the_agent_the_run_registered(api: Api, keys: tuple[str, str]) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["B6"], agent=agent, tenant=tenant, now=api.clock.now, people="engine")

        cards = await play(run, wait=operator.wait, patience=20)

    mandate, registered, decided = (card.call for card in cards)
    assert mandate is not None and registered is not None and decided is not None
    dealhunter = registered.response["agent_id"]
    assert registered.response["name"] == "DealHunter"
    assert decided.request is not None and decided.request["agent_id"] == dealhunter
    assert dealhunter not in mandate.response["allowed_agent_ids"]


async def test_e5_shows_the_refusal_on_its_card(api: Api, keys: tuple[str, str]) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["E5"], agent=agent, tenant=tenant, now=api.clock.now, people="engine")

        cards = await play(run, wait=operator.wait, patience=20)

    refused = next(card for card in cards if card.refused)
    assert refused.actor == "agent"
    assert refused.refused == "INSUFFICIENT_SCOPE"
    assert refused.call is not None and refused.call.kind == "route"


async def test_the_cli_prints_the_consent_link_and_waits_for_asha(
    api: Api, keys: tuple[str, str]
) -> None:
    out: list[str] = []
    operator = Operator(api, out)  # approves through the link the CLI prints
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["E1"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=operator.wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0, "\n".join(out)
    assert operator.used, "the CLI never printed a Consent link"
    assert any("approved" in line for line in out)


async def test_d2_shows_the_mismatch_on_the_card_and_on_ashas_consent_screen(
    api: Api, keys: tuple[str, str]
) -> None:
    scenario = catalogue()["D2"]
    script_the_model(api, scenario)
    async with clients(api, keys) as (agent, tenant):
        # A visitor plays Asha: stop while she is looking at her screen.
        run = Run(scenario, agent=agent, tenant=tenant, now=api.clock.now)
        cards = [await run.next() for _ in range(4)]

        checked = next(card for card in cards if card.intent)
        asked = cards[-1]
        assert asked.waiting and asked.link is not None
        screen = await tenant.get(
            "/v1/consent-link", headers={"Consent-Link": asked.link.split("#", 1)[1]}
        )

    assert checked.intent is not None
    assert (checked.intent.verdict, checked.intent.scripted) == ("mismatch", "mismatch")
    assert not checked.intent.differs
    assert screen.json()["intent_verdict"] == "mismatch"
    assert [r["code"] for r in screen.json()["reasons"]] == ["INTENT_MISMATCH"]
    assert "doesn't match what you asked" in screen.json()["reasons"][0]["text"]


async def test_a_live_verdict_unlike_the_scripted_one_is_flagged_and_the_run_carries_on(
    api: Api, keys: tuple[str, str]
) -> None:
    api.gateway.script.append("MISMATCH")  # D1 scripts a match
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["D1"], agent=agent, tenant=tenant, now=api.clock.now)

        cards = await play(run, wait=operator.wait, patience=20)

    checked = cards[1]
    assert checked.intent is not None
    assert (checked.intent.verdict, checked.intent.scripted) == ("mismatch", "match")
    assert checked.intent.differs
    decided = cards[-1]
    assert decided.decision is not None
    assert decided.decision.reason_codes == ["INTENT_MISMATCH"]
    assert any("live model said mismatch" in m for m in decided.mismatches)


async def test_a_capped_check_shows_unknown_with_its_cause(api: Api, keys: tuple[str, str]) -> None:
    api.gateway.script.append(ModelSpendCapReached("daily cap"))
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["D1"], agent=agent, tenant=tenant, now=api.clock.now)

        cards = await play(run, wait=operator.wait, patience=20)

    checked = cards[1]
    assert checked.intent is not None
    assert (checked.intent.verdict, checked.intent.failure_cause) == ("unknown", "capped")
    assert checked.intent.differs


async def test_the_cli_prints_the_cart_checks_verdict(api: Api, keys: tuple[str, str]) -> None:
    scenario = catalogue()["D4"]
    out: list[str] = []
    script_the_model(api, scenario)
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            scenario,
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=Operator(api, []).wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0, "\n".join(out)
    assert any("check_intent: unknown (scripted: unknown)" in line for line in out), out


async def test_g1_builds_a_strong_pack_the_reviewer_signs_and_verify_pack_checks(
    api: Api, keys: tuple[str, str]
) -> None:
    scenario = catalogue()["G1"]
    operator = Operator(api, [])
    script_the_model(api, scenario)
    async with clients(api, keys) as (agent, tenant):
        run = Run(scenario, agent=agent, tenant=tenant, now=api.clock.now, people="engine")
        cards = await play(run, wait=operator.wait, patience=20)
        verification = await run.verify()

    built = next(card for card in cards if card.dispute and card.dispute.status == "in_review")
    assert built.dispute is not None
    assert (built.dispute.pack_version, built.dispute.evidence_strength) == (1, "strong")
    assert built.dispute.narrative_source == "model"
    signed = next(card for card in cards if card.actor == "reviewer")
    assert signed.link is not None and "/dispute#" in signed.link
    assert signed.dispute is not None and signed.dispute.status == "ready"
    assert signed.dispute.signed_off_version == 1
    checked = cards[-1]
    assert checked.pack_check is not None and checked.pack_check.clean
    assert [(v.version, v.signed_off) for v in checked.pack_check.versions] == [(1, True)]
    assert verification is not None and verification.pack is not None
    assert verification.pack.clean


async def test_g8_flags_a_narrative_written_by_code(api: Api, keys: tuple[str, str]) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["G8"], agent=agent, tenant=tenant, now=api.clock.now, people="engine")
        cards = await play(run, wait=operator.wait, patience=20)

    built = next(card for card in cards if card.dispute and card.dispute.status == "in_review")
    assert built.dispute is not None
    assert built.dispute.narrative_source == "template"
    assert built.dispute.narrative_note == "model narrative unavailable"


async def test_a_visitor_reviewer_signs_off_in_the_dispute_viewer(
    api: Api, keys: tuple[str, str]
) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["H7"], agent=agent, tenant=tenant, now=api.clock.now)
        card = await run.next()
        while card.actor != "reviewer":
            if card.waiting:
                operator.wait()
            card = await run.next()
        assert card.waiting and card.link is not None
        assert (await run.next(card.step)).waiting  # nobody has signed yet

        token = card.link.split("#", 1)[1]
        signed = await tenant.post(
            "/v1/review-link/sign-off",
            headers={"Review-Link": token, "Idempotency-Key": "visitor-sign-off"},
            json={"pack_version": 1},
        )
        assert signed.status_code == 200, signed.text
        after = await run.next(card.step)

    assert not after.waiting
    assert after.dispute is not None and after.dispute.status == "ready"


async def test_the_cli_plays_g1_signed_off_through_the_review_link(
    api: Api, keys: tuple[str, str]
) -> None:
    out: list[str] = []
    operator = Operator(api, out)  # signs off through the Review link the CLI prints
    script_the_model(api, catalogue()["G1"])
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["G1"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=operator.wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0, "\n".join(out)
    assert operator.used, "the CLI never printed a Review link"
    assert any("strength strong" in line for line in out), out
    assert any("verify-pack: clean" in line for line in out), out


async def test_a_decision_unlike_its_steps_expected_outcome_is_reported(
    api: Api, keys: tuple[str, str]
) -> None:
    h1 = catalogue()["H1"]
    steps = list(h1.steps)
    steps[3] = steps[3].model_copy(update={"expect_outcome": "allow"})  # it is blocked
    scenario = h1.model_copy(update={"steps": steps})
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(scenario, agent=agent, tenant=tenant, now=api.clock.now, people="engine")

        cards = await play(run, wait=operator.wait, patience=20)

    assert cards[-1].mismatches == ["step 4 request_decision: expected allow, got block"]


async def test_h1_refunds_in_two_parts_and_the_blocked_order_is_then_allowed(
    api: Api, keys: tuple[str, str]
) -> None:
    operator = Operator(api, [])
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["H1"], agent=agent, tenant=tenant, now=api.clock.now)

        cards = await play(run, wait=operator.wait, patience=20)

    outcomes = [card.decision.outcome for card in cards if card.decision is not None]
    assert outcomes == ["allow", "block", "allow"]
    refunds = [
        card.call.response
        for card in cards
        if card.call and card.call.name.startswith("GET /v1/payments/{payment_id}/refunds/")
    ]
    assert [(r["amount"]["minor"], r["status"]) for r in refunds] == [
        (50000, "processed"),
        (75000, "processed"),
    ]


async def test_the_cli_plays_h1_and_prints_each_refund(api: Api, keys: tuple[str, str]) -> None:
    out: list[str] = []
    operator = Operator(api, out)
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["H1"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=operator.wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0, "\n".join(out)
    assert any(
        "request_decision: block (Reason codes: MONTHLY_CAP_EXCEEDED" in line for line in out
    )
    assert any(line.endswith(" processed") and "refunds" in line for line in out), out


async def test_waiting_gives_up_and_says_on_what(api: Api, keys: tuple[str, str]) -> None:
    out: list[str] = []
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()["H1"],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=lambda: None,  # no worker settles the Payment
            now=api.clock.now,
            patience=3,
        )

    assert code == 1
    assert out[-1].startswith("Failed at 'get_payment")
    assert out[-1].endswith("still waiting after 3 checks")


async def play_f11(
    api: Api, keys: tuple[str, str], razorpay: FakeRazorpay
) -> tuple[Run, list[Card]]:
    async with clients(api, keys) as (agent, tenant):
        run = Run(catalogue()["F11"], agent=agent, tenant=tenant, now=api.clock.now)
        return run, await play(run, wait=Operator(api, [], None, razorpay).wait, patience=20)


async def test_f11_goes_from_checkout_to_a_scheduled_payment(
    api: Api, real_keys: tuple[str, str], razorpay: FakeRazorpay
) -> None:
    _, cards = await play_f11(api, real_keys, razorpay)

    asking, granted = cards[0], cards[1]
    registration, order = razorpay.orders
    assert asking.waiting and asking.registration is not None
    assert asking.registration.registration_id == registration["id"]
    assert asking.registration.charge_id is None
    assert granted.registration is not None and granted.call is not None
    [charge] = razorpay.payments[registration["id"]]
    assert granted.registration.charge_id == charge["id"]
    assert granted.call.response["rail_token"]["token_ref"] == charge["token_id"]
    paid = next(c.call for c in cards if c.call and c.call.name == "create_payment")
    assert (paid.response["status"], paid.response["rail"]) == ("scheduled", "razorpay")
    assert paid.response["debit_after"] is not None
    shown = cards[-1].call
    assert shown is not None
    assert shown.response["rail_order_id"] == order["id"]
    assert shown.response["debit_after"] == paid.response["debit_after"]


async def test_f11_waits_while_razorpays_search_doesnt_list_the_order(
    api: Api, real_keys: tuple[str, str], razorpay: FakeRazorpay
) -> None:
    razorpay.receipts_listed = False
    operator = Operator(api, [], None, razorpay)
    async with clients(api, real_keys) as (agent, tenant):
        run = Run(catalogue()["F11"], agent=agent, tenant=tenant, now=api.clock.now)
        await run.next()
        operator.wait()
        for _ in range(3):  # the grant, the Decision and the Payment
            await run.next()

        looking = await run.next()
        razorpay.receipts_listed = True
        found = await run.next()

    assert looking.waiting and looking.call is not None
    assert looking.call.response["status"] == "not_listed"
    assert found.finished and found.mismatches == []


async def test_f11s_one_day_mandate_ends_before_razorpay_allows_the_debit(
    api: Api, real_keys: tuple[str, str], razorpay: FakeRazorpay
) -> None:
    """So a demo run never reaches a real debit: the Payment fails and is Voided."""
    run, _ = await play_f11(api, real_keys, razorpay)
    assert run.payment is not None and run.decision is not None
    api.clock.advance(timedelta(hours=36, minutes=6))
    razorpay.now = int(api.clock.now().timestamp())
    rail = RazorpayRail(KEY_ID, SecretStr(KEY_SECRET), transport=razorpay.transport())

    run_debit_step(api.store, rail, api.clock, on_rail="razorpay")

    tenant = api.tenants[-1]
    with api.store.transaction(tenant) as tx:
        payment = tx.get_payment(PaymentId(run.payment["payment_id"]))
        void = tx.get_void(DecisionId(run.decision["decision_id"]))
    assert payment is not None
    assert (payment.status, payment.failure_code) == ("failed", "MANDATE_EXPIRED")
    assert void is not None
    assert not any(r.url.path.endswith("/recurring") for r in razorpay.requests)


def test_the_cli_refuses_f11_which_needs_a_browser(capsys: pytest.CaptureFixture[str]) -> None:
    keys = {"demo_agent_key": "apg_test_a", "demo_tenant_key": "apg_test_b"}

    code = main(["--base-url", "http://localhost:8000", "--scenario", "F11"], make_settings(**keys))

    assert code == 2
    assert "Razorpay Checkout" in capsys.readouterr().err


async def test_f12_pays_and_refunds_through_razorpay_itself(
    api: Api, razorpay: FakeRazorpay
) -> None:
    keys = demo_keys(api, razorpay)
    async with clients(api, keys) as (agent, tenant):
        run = Run(
            catalogue()["F12"], agent=agent, tenant=tenant, now=api.clock.now, people="engine"
        )

        cards = await play(run, wait=Operator(api, [], None, razorpay).wait, patience=20)
        verified = await run.verify()

    assert cards[-1].mismatches == []
    [order] = razorpay.orders
    [payment] = razorpay.payments[order["id"]]
    [refund] = razorpay.refunds[payment["id"]]
    approved = next(c for c in cards if c.actor == "payer")
    assert approved.call is not None
    assert approved.call.request == {"upi_address": "su•••@razorpay"}
    assert approved.call.response["status"] == "scheduled"  # only a webhook captures it
    paid = next(c.call for c in reversed(cards) if c.call and c.call.name == "get_payment")
    assert paid.response["rail_payment_id"] == payment["id"]
    refunded = cards[-1].call
    assert refunded is not None
    assert refunded.response["rail_refund_id"] == refund["id"]
    assert verified is not None and verified.chain.clean


async def test_f13_declined_at_razorpay_voids_the_decision(
    api: Api, razorpay: FakeRazorpay
) -> None:
    keys = demo_keys(api, razorpay)
    async with clients(api, keys) as (agent, tenant):
        run = Run(
            catalogue()["F13"], agent=agent, tenant=tenant, now=api.clock.now, people="engine"
        )

        cards = await play(run, wait=Operator(api, [], None, razorpay).wait, patience=20)
        verified = await run.verify()

    assert cards[-1].mismatches == []
    assert cards[-1].refused == "DECISION_ALREADY_VOIDED"
    assert verified is not None and verified.chain.clean
    [order] = razorpay.orders
    assert [p["status"] for p in razorpay.payments[order["id"]]] == ["failed"]


@pytest.mark.parametrize(
    ("scenario", "address"), [("F12", "success@razorpay"), ("F13", "failure@razorpay")]
)
async def test_the_cli_answers_a_real_upi_step_with_razorpays_test_address(
    api: Api, razorpay: FakeRazorpay, scenario: str, address: str
) -> None:
    out: list[str] = []
    keys = demo_keys(api, razorpay)
    async with clients(api, keys) as (agent, tenant):
        code = await run_scenario(
            catalogue()[scenario],
            agent=agent,
            tenant=tenant,
            say=out.append,
            wait=Operator(api, [], None, razorpay).wait,
            now=api.clock.now,
            patience=20,
        )

    assert code == 0, out
    assert f"Asha answers on UPI with the test address {address}" in "\n".join(out)


@pytest.mark.parametrize(
    "scenario", [s for s in catalogue().values() if len(s.payment_modes) > 1], ids=lambda s: s.id
)
async def test_the_payment_mode_never_changes_a_decision(
    api: Api, razorpay: FakeRazorpay, scenario: Scenario
) -> None:
    found: dict[str, list[object]] = {}
    for mode in scenario.payment_modes:
        played = in_mode(scenario, mode)
        keys = demo_keys(api, razorpay if played.real else None)
        operator = Operator(api, [], None, razorpay if played.real else None)
        script_the_model(api, played)
        async with clients(api, keys) as (agent, tenant):
            run = Run(played, agent=agent, tenant=tenant, now=api.clock.now, people="engine")
            cards = await play(run, wait=operator.wait, patience=20)
        assert cards[-1].mismatches == []
        found[mode] = [
            (d.outcome, d.reason_codes, d.policy_pack, d.pack_hash, d.rule_results)
            for d in (card.decision for card in cards)
            if d is not None
        ]

    card, *others = found.values()
    assert card and all(other == card for other in others)


@pytest.mark.parametrize("mode", ["simulated_upi", "real_upi"])
async def test_a_upi_run_of_a_card_story_is_paid_by_its_one_approval(
    api: Api, razorpay: FakeRazorpay, mode: str
) -> None:
    real = razorpay if mode == "real_upi" else None
    keys = demo_keys(api, real)
    async with clients(api, keys) as (agent, tenant):
        played = in_mode(catalogue()["F1"], mode)  # type: ignore[arg-type]
        run = Run(played, agent=agent, tenant=tenant, now=api.clock.now, people="engine")
        cards = await play(run, wait=Operator(api, [], None, real).wait, patience=20)

    [asked] = [card for card in cards if card.upi]
    assert asked.call is not None
    assert asked.call.response["rail"] == ("razorpay" if real else "mock")
    assert len(razorpay.orders) == (1 if real else 0)


async def test_earlier_payments_on_upi_were_approved_too(api: Api, keys: tuple[str, str]) -> None:
    """A2's history: on UPI an unapproved Payment would fail and Void its Decision."""
    played = in_mode(catalogue()["A2"], "simulated_upi")
    script_the_model(api, played)
    async with clients(api, keys) as (agent, tenant):
        run = Run(played, agent=agent, tenant=tenant, now=api.clock.now, people="engine")
        await run.next()
        with api.store.transaction(api.tenants[-1]) as tx:
            rows, _ = tx.read_audit_chain()
            payments = {
                json.loads(row.body)["payment"]["payment_id"]
                for row in rows
                if row.kind == "payment"
            }
            [paid] = [tx.get_payment(PaymentId(payment_id)) for payment_id in payments]

    assert paid is not None and paid.upi_address is not None
