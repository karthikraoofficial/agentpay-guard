"""Each Tenant may ask for a limited number of Decisions a minute, counted in Postgres so it
holds across API workers (#385). A limited request writes no Decision and no Audit record,
and leaves its Idempotency-Key free."""

from datetime import timedelta

from tests.api.conftest import Api
from tests.api.test_decisions import Pay
from tests.api.test_tenants_payers_agents import assert_problem
from tests.conftest import make_settings


def _limited(api: Api, per_minute: int) -> Pay:
    api.use_settings(make_settings(decision_rate_limit_per_minute=per_minute))
    return Pay(api)


def test_the_decision_over_the_limit_is_refused_with_when_to_retry(api: Api) -> None:
    pay = _limited(api, 3)
    answers = [pay.ask() for _ in range(4)]

    assert [a.status_code for a in answers] == [200, 200, 200, 429]
    assert_problem(answers[3], 429, "RATE_LIMITED")
    assert answers[3].headers["Retry-After"] == "60"  # the test clock sits on a minute's start


def test_retry_after_counts_down_to_the_next_minute(api: Api) -> None:
    pay = _limited(api, 1)
    pay.ask()
    api.clock.advance(timedelta(seconds=45))

    refused = pay.ask()

    assert_problem(refused, 429, "RATE_LIMITED")
    assert refused.headers["Retry-After"] == "15"


def test_the_limit_lifts_in_the_next_minute(api: Api) -> None:
    pay = _limited(api, 1)
    pay.ask()
    assert pay.ask().status_code == 429

    api.clock.advance(timedelta(seconds=60))

    assert pay.ask().status_code == 200


def test_a_limited_request_writes_nothing_and_leaves_its_key_free(api: Api) -> None:
    pay = _limited(api, 1)
    pay.ask()
    refused = pay.ask(key="retry-me")
    with api.store.transaction(pay.tenant_id()) as tx:
        records_before = len(tx.read_audit_chain()[0])

    api.clock.advance(timedelta(seconds=60))
    retried = pay.ask(key="retry-me")

    assert refused.status_code == 429
    assert retried.status_code == 200 and "Idempotent-Replayed" not in retried.headers
    with api.store.transaction(pay.tenant_id()) as tx:
        assert len(tx.read_audit_chain()[0]) == records_before + 1  # only the retried Decision


def test_a_replay_of_an_answered_request_still_counts(api: Api) -> None:
    pay = _limited(api, 2)
    first = pay.ask(key="same")

    again = pay.ask(key="same")
    third = pay.ask()

    assert again.json() == first.json()
    assert third.status_code == 429  # the replay used the second slot


def test_tenants_are_limited_apart(api: Api) -> None:
    api.use_settings(make_settings(decision_rate_limit_per_minute=1))
    ours, theirs = Pay(api, "ours"), Pay(api, "theirs")
    ours.ask()

    assert ours.ask().status_code == 429
    assert theirs.ask().status_code == 200


def test_only_decisions_count(api: Api) -> None:
    pay = _limited(api, 1)
    for _ in range(5):
        assert (
            api.client.get(f"/v1/mandates/{pay.mandate_id}", headers=pay.tenant).status_code == 200
        )

    assert pay.ask().status_code == 200


def test_the_default_limit_is_far_above_ordinary_use(api: Api) -> None:
    pay = Pay(api)

    assert all(pay.ask().status_code == 200 for _ in range(25))
