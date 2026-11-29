"""One-time UPI Payments on the mock rail (#302, ADR-0034).

After an allow the Agent makes the Payment as on a card, but it waits, scheduled, for the
Payer: the Payer's app sends a UPI address with POST /v1/payments/{id}/upi-collect, the
rail asks the Payer to approve, and approving captures the Payment. A decline fails it and
Voids the Decision, and so does no approval by the end of the Payment window. The address
goes to the rail and is kept only masked."""

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from adapters.memory.rail import MockRail
from core.domain.payments import PaymentId
from core.domain.rails import RailToken
from core.ports import RailCharge, RailUnavailable
from core.reconcile import sweep
from core.upi_window import run_upi_window_step
from tests.api.conftest import Api
from tests.api.test_payments import Payments
from tests.api.test_tenants_payers_agents import assert_problem
from tests.packs import phase_1_packs

WINDOW = timedelta(minutes=15)  # default@1.0.0's Payment window

UPI_TOKEN = RailToken(
    rail="mock",
    customer_ref="cust_mock",
    token_ref="token_mock_upi",  # noqa: S106 - a Rail token ref, not a password
    display="UPI",
    instrument_kind="upi_once",
)


@pytest.fixture
def upi(api: Api, tmp_path: Path) -> Payments:
    api.use_packs(phase_1_packs(tmp_path))
    return Payments(api, rail_token=UPI_TOKEN)


def paid(upi: Payments) -> dict[str, Any]:
    response = upi.pay(upi.allow()["decision_id"])
    assert response.status_code == 202, response.text
    payment: dict[str, Any] = response.json()
    return payment


def test_a_upi_payment_waits_for_the_payer_until_the_window_ends(upi: Payments) -> None:
    payment = paid(upi)

    assert payment["status"] == "scheduled"
    assert payment["rail_payment_id"] is None
    assert payment["instrument_kind"] == "upi_once"
    assert payment["approve_by"] == (upi.api.clock.now() + WINDOW).isoformat().replace(
        "+00:00", "Z"
    )
    assert upi.charges(payment["payment_id"]) == 0  # nothing reaches the rail yet


def collect(upi: Payments, payment: dict[str, Any], vpa: str, headers=None):  # type: ignore[no-untyped-def]
    return upi.api.post(
        f"/v1/payments/{payment['payment_id']}/upi-collect",
        headers or upi.consent,
        {"upi_address": vpa},
    )


def settle(upi: Payments, payment: dict[str, Any]) -> dict[str, Any]:
    upi.api.rail.settle(upi.tenant_id(), PaymentId(payment["payment_id"]))
    upi.api.clock.advance(timedelta(seconds=1))
    sweep(upi.api.store, upi.api.rail, upi.api.clock, timedelta(0))
    body: dict[str, Any] = upi.payment(payment["payment_id"]).json()
    return body


def test_the_payer_approving_at_the_rail_captures_it(upi: Payments) -> None:
    payment = paid(upi)

    response = collect(upi, payment, "asha.k@okbank")

    assert response.status_code == 202, response.text
    sent = response.json()
    assert sent["status"] == "scheduled"
    assert sent["rail_payment_id"].startswith("pay_mock_")
    assert sent["upi_address"] == "as•••@okbank"
    assert upi.charges(payment["payment_id"]) == 1
    assert settle(upi, payment)["status"] == "captured"


def voided(upi: Payments, decision_id: str) -> bool:
    return any(r.kind == "void" and r.decision_id == decision_id for r in upi.chain())


def test_the_payer_declining_fails_it_and_voids_the_decision(upi: Payments) -> None:
    payment = paid(upi)

    response = collect(upi, payment, "failure@mock")

    assert response.status_code == 202, response.text
    failed = response.json()
    assert (failed["status"], failed["failure_code"]) == ("failed", "BAD_REQUEST_ERROR")
    assert upi.charges(payment["payment_id"]) == 0
    assert voided(upi, payment["decision_id"])


def window_step(upi: Payments) -> None:
    run_upi_window_step(upi.api.store, upi.api.clock)


def test_no_approval_by_the_window_end_fails_it_and_voids_the_decision(upi: Payments) -> None:
    payment = paid(upi)
    upi.api.clock.advance(WINDOW - timedelta(seconds=1))
    sweep(upi.api.store, upi.api.rail, upi.api.clock, timedelta(0))
    window_step(upi)
    assert upi.payment(payment["payment_id"]).json()["status"] == "scheduled"

    upi.api.clock.advance(timedelta(seconds=1))
    window_step(upi)

    failed = upi.payment(payment["payment_id"]).json()
    assert (failed["status"], failed["failure_code"]) == ("failed", "UPI_NOT_APPROVED")
    assert voided(upi, payment["decision_id"])


def test_the_payer_cant_approve_once_the_window_has_ended(upi: Payments) -> None:
    payment = paid(upi)
    upi.api.clock.advance(WINDOW)

    response = collect(upi, payment, "asha.k@okbank")

    assert_problem(response, 409, "PAYMENT_WINDOW_CLOSED")
    window_step(upi)
    assert collect(upi, payment, "asha.k@okbank").json()["code"] == "PAYMENT_NOT_AWAITING_PAYER"
    assert upi.charges(payment["payment_id"]) == 0  # never captured late


def captured(upi: Payments, vpa: str = "asha.k@okbank") -> dict[str, Any]:
    payment = paid(upi)
    assert collect(upi, payment, vpa).status_code == 202
    body = settle(upi, payment)
    assert body["status"] == "captured", body
    return body


def test_a_captured_upi_payment_refunds_through_the_refund_api(upi: Payments) -> None:
    payment = captured(upi)
    manage = upi.api.new_key(upi.tenant_id(), {"manage"})

    response = upi.api.post(
        f"/v1/payments/{payment['payment_id']}/refunds",
        manage,
        {"amount": payment["amount"]},
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "processed"
    assert upi.payment(payment["payment_id"]).json()["refunded"] == payment["amount"]


def test_the_upi_address_is_kept_only_masked(upi: Payments) -> None:
    payment = captured(upi, "asha.kumar@okbank")

    shown = upi.payment(payment["payment_id"]).text
    sealed = [upi.audit(r.audit_record_id).body for r in upi.chain()]

    assert "as•••@okbank" in shown
    assert "asha.kumar" not in shown
    assert not any(b"asha.kumar" in body for body in sealed)
    assert not any(b"okbank" in body for body in sealed)  # no instrument in the Audit chain


@pytest.mark.parametrize("vpa", ["asha", "@okbank", "a@b", "asha@ok bank", "x" * 70 + "@okbank"])
def test_a_malformed_upi_address_is_refused_and_not_echoed(upi: Payments, vpa: str) -> None:
    payment = paid(upi)

    response = collect(upi, payment, vpa)

    assert_problem(response, 422, "VALIDATION_FAILED")
    assert vpa not in response.text
    assert upi.payment(payment["payment_id"]).json()["upi_address"] is None


def test_a_card_payment_has_nothing_for_the_payer_to_approve(api: Api, tmp_path: Path) -> None:
    api.use_packs(phase_1_packs(tmp_path))
    card = Payments(api)
    payment = card.pay(card.allow()["decision_id"]).json()

    assert_problem(collect(card, payment, "asha.k@okbank"), 409, "NOT_UPI_PAYMENT")


class LosesCollect(MockRail):
    """A rail whose collect times out: before it reached the rail, or just after."""

    def __init__(self, *, reached: bool) -> None:
        super().__init__()
        self._reached = reached
        self.during: Callable[[], None] = lambda: None

    def collect(self, *args: Any) -> RailCharge:
        self.during()
        if self._reached:
            super().collect(*args)
        raise RailUnavailable("mock collect timed out")


def lossy(api: Api, packs: Path, *, reached: bool) -> tuple[Payments, LosesCollect]:
    rail = LosesCollect(reached=reached)
    api.rail = rail
    api.use_packs(phase_1_packs(packs))
    return Payments(api, rail_token=UPI_TOKEN), rail


def test_replaying_the_payment_never_charges_without_the_payer(api: Api, tmp_path: Path) -> None:
    upi, _ = lossy(api, tmp_path, reached=False)
    decision_id = upi.allow()["decision_id"]
    payment = upi.pay(decision_id, key="pay-once").json()
    assert collect(upi, payment, "asha.k@okbank").status_code == 202

    upi.pay(decision_id, key="pay-once")

    assert upi.charges(payment["payment_id"]) == 0


def test_the_sweep_leaves_a_collect_in_flight_alone(api: Api, tmp_path: Path) -> None:
    upi, rail = lossy(api, tmp_path, reached=True)
    payment = paid(upi)
    api.clock.advance(timedelta(minutes=10))  # the Payer took a while

    def sweep_now() -> None:
        sweep(api.store, rail, api.clock, timedelta(minutes=5))

    rail.during = sweep_now

    sent = collect(upi, payment, "asha.k@okbank").json()

    assert sent["status"] == "scheduled"
    api.clock.advance(timedelta(minutes=6))  # the lost answer is found by Payment id
    rail.settle(upi.tenant_id(), PaymentId(payment["payment_id"]))
    sweep_now()
    assert upi.payment(payment["payment_id"]).json()["status"] == "captured"
