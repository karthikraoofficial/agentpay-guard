"""Operator commands, run as `uv run python -m api.admin <command>`.

- `create-tenant <name>`: creates a Tenant and prints two API keys once: an agent key
  (`decide`) for its Agents and a tenant key (`consent`, `manage`) for its own back end
  (ADR-0011). Only hashes are stored.
- `create-key --tenant <id> --scopes decide,consent,manage`: issues another key with
  exactly those scopes. With `--agent <id>` the key speaks for that one Agent: its
  requests need no agent_id, and another one is refused (#375). Exit 3 if there is no
  such Tenant, or the Agent isn't one of its own.
- `create-console-user --tenant <id> --email <email> [--role owner|member]`: adds a person who
  can sign in to the Console by emailed link (#384). Exit 3 if there is no such Tenant or the
  email is already a user.
- Keys are live (`apg_live_`) when `AGENTPAY_ENV=production`, test (`apg_test_`)
  otherwise. `--test` on either command issues test keys even in production: the hosted
  demo runs with env=production, and its Demo runner takes only test keys (ADR-0031).
- `replay <audit_record_id> --tenant <id>`: re-runs a recorded engine run (a Decision,
  or an approved or blocked Consent resolution) and checks the output is byte-identical.
  A declined or expired resolution has nothing to re-run and exits 0. Exit 0 identical,
  1 different (a diff is printed), 2 pack missing or not the recorded one, 3 no such
  record for that Tenant.
- `verify --tenant <id>`: walks the Tenant's Audit chain. Exit 0 clean, 1 broken (the
  first broken seq is printed).
- `verify-pack <dispute_id> --tenant <id>`: rebuilds the Dispute's Evidence bundle from
  the Audit chain and checks every stored pack version against it, its recorded Policy
  pack and its Sign-off (core.pack_verify), then walks the chain. Exit 0 clean,
  1 different, 2 a recorded Policy pack can't be loaded, 3 no such Dispute.
- `fail-unknown-debit <payment_id> --tenant <id> --reason <text>`: fails a Payment whose
  card debit outcome has been unknown for at least 72 hours, once this command's own
  lookup on the rail answers and shows no payment (core.unknown_debits, ADR-0037). The
  reason goes in the Audit record only. Exit 0 failed, 1 refused (nothing changed),
  3 no such Payment.
"""

import argparse
from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import create_engine

from adapters.postgres.store import PostgresStore
from adapters.rails import build_rails
from adapters.system_clock import SystemClock
from core.audit_inspection import replay_record as inspect_replay
from core.audit_inspection import verify_tenant_chain
from core.domain.console import ConsoleRole, ConsoleUser, ConsoleUserId
from core.domain.decisions import AuditRecordId
from core.domain.disputes import DisputeId
from core.domain.parties import (
    ALL_SCOPES,
    AgentId,
    ApiKeyScope,
    api_key_prefix,
    hash_api_key,
    new_api_key,
    new_id,
)
from core.domain.payments import PaymentId
from core.domain.rails import RailName
from core.domain.sandbox import idle_since
from core.pack_verify import verify_pack
from core.ports import (
    Clock,
    ConsoleDirectory,
    PaymentRail,
    SandboxDirectory,
    TenantDirectory,
    TenantId,
    UnitOfWork,
)
from core.settings import get_settings
from core.unknown_debits import fail_unknown_debit

Out = Callable[[str], None]

IDENTICAL, DIFFERENT, PACK_PROBLEM, NOT_FOUND = 0, 1, 2, 3


AGENT_SCOPES: frozenset[ApiKeyScope] = frozenset({"decide"})
TENANT_SCOPES: frozenset[ApiKeyScope] = frozenset({"consent", "manage"})


def create_tenant(
    directory: TenantDirectory, name: str, *, live: bool, clock: Clock
) -> tuple[TenantId, str, str]:
    """Create a Tenant with an agent key and a tenant key. Returns the id and both keys,
    which are never retrievable again."""
    tenant_id = TenantId(new_id("ten"))
    directory.create_tenant(tenant_id, name, clock.now())
    agent_key = create_key(directory, tenant_id, AGENT_SCOPES, live=live, clock=clock)
    tenant_key = create_key(directory, tenant_id, TENANT_SCOPES, live=live, clock=clock)
    if agent_key is None or tenant_key is None:  # the Tenant was created just above
        raise RuntimeError(f"Tenant {tenant_id} vanished while its keys were issued")
    return tenant_id, agent_key, tenant_key


def create_console_user(
    directory: ConsoleDirectory, tenant_id: TenantId, email: str, role: ConsoleRole, clock: Clock
) -> ConsoleUser | None:
    """Add a Console user (#384). None if there is no such Tenant, the email isn't an
    address, or the email already belongs to a user: one email is one user, in one Tenant."""
    try:
        user = ConsoleUser(
            user_id=ConsoleUserId(new_id("usr")),
            tenant_id=tenant_id,
            email=email,
            role=role,
            created_at=clock.now(),
        )
    except ValidationError:
        return None
    return user if directory.add_console_user(user) else None


def create_key(
    directory: TenantDirectory,
    tenant_id: TenantId,
    scopes: frozenset[ApiKeyScope],
    *,
    live: bool,
    clock: Clock,
    agent_id: AgentId | None = None,
) -> str | None:
    """Issue a key with `scopes`, bound to `agent_id` if given. None if there is no such
    Tenant, or the Agent isn't one of its own."""
    key = new_api_key(live=live)
    stored = directory.add_api_key(
        tenant_id, api_key_prefix(key), hash_api_key(key), scopes, clock.now(), agent_id
    )
    return key if stored else None


def _scope_list(value: str) -> frozenset[ApiKeyScope]:
    scopes = {s.strip() for s in value.split(",") if s.strip()}
    unknown = scopes - ALL_SCOPES
    if not scopes or unknown:
        raise argparse.ArgumentTypeError(
            f"scopes must be a comma-separated subset of {', '.join(sorted(ALL_SCOPES))}"
        )
    return frozenset(s for s in ALL_SCOPES if s in scopes)


def _label(scopes: frozenset[ApiKeyScope]) -> str:
    return ", ".join(sorted(scopes))


def replay_record(
    store: UnitOfWork, tenant_id: TenantId, audit_record_id: str, packs_dir: Path, out: Out
) -> int:
    with store.transaction(tenant_id) as tx:
        sealed = tx.get_audit_record(AuditRecordId(audit_record_id))
    if sealed is None:
        out(f"No Audit record {audit_record_id} for Tenant {tenant_id}.")
        return NOT_FOUND
    report = inspect_replay(sealed, packs_dir)
    if report.status == "nothing_to_replay":
        out(
            f"Nothing to re-run: {audit_record_id} (seq {report.seq}) is a {report.detail} with "
            "no engine run. It parses; `verify` checks its place in the chain."
        )
        return IDENTICAL
    if report.status == "pack_problem":
        out(f"Cannot replay with the recorded Policy pack: {report.detail}")
        return PACK_PROBLEM
    if report.identical:
        out(f"Identical: {audit_record_id} (seq {report.seq}) replays byte for byte.")
        return IDENTICAL
    out(f"Different: {audit_record_id} (seq {report.seq}) does not replay identically.")
    out(report.difference or "")
    return DIFFERENT


def verify_chain(store: UnitOfWork, tenant_id: TenantId, out: Out) -> int:
    with store.transaction(tenant_id) as tx:
        report = verify_tenant_chain(tx)
    if report.clean:
        out(f"Clean: {report.record_count} Audit records for Tenant {tenant_id} chain correctly.")
        return IDENTICAL
    out(
        f"Broken: the Audit chain for Tenant {tenant_id} first fails at seq "
        f"{report.first_broken_seq}."
    )
    return DIFFERENT


def verify_pack_command(
    store: UnitOfWork, tenant_id: TenantId, dispute_id: str, packs_dir: Path, out: Out
) -> int:
    report = verify_pack(store, tenant_id, DisputeId(dispute_id), packs_dir)
    if report is None:
        out(f"No Dispute {dispute_id} for Tenant {tenant_id}.")
        return NOT_FOUND
    if not report.versions:
        out(f"Dispute {dispute_id}: no pack built yet.")
    for check in report.versions:
        for problem in check.problems:
            out(f"Pack v{check.version}: {problem}.")
        if not check.problems:
            out(f"Pack v{check.version}: matches the Audit chain.")
            if check.signed_off:
                out(f"Pack v{check.version}: matches its Sign-off.")
    for problem in report.pack_problems:
        out(problem)
    chain = verify_chain(store, tenant_id, out)
    if not report.clean or chain != IDENTICAL:
        return DIFFERENT
    return PACK_PROBLEM if report.pack_problems else IDENTICAL


def fail_unknown_debit_command(
    store: UnitOfWork,
    rails: Mapping[RailName, PaymentRail],
    tenant_id: TenantId,
    payment_id: str,
    reason: str,
    clock: Clock,
    out: Out,
) -> int:
    outcome = fail_unknown_debit(store, rails, tenant_id, PaymentId(payment_id), reason, clock)
    out(outcome.message)
    if outcome.refusal is None:
        return IDENTICAL
    return NOT_FOUND if outcome.refusal == "not_found" else DIFFERENT


def disable_idle_sandboxes(
    directory: SandboxDirectory, clock: Clock, out: Out, *, dry_run: bool = False
) -> int:
    """Disable every sandbox with no Decision in 30 days, made more than 30 days ago (#386,
    ADR-0045): each key is revoked at once. Nothing is deleted, and its Audit chain still
    verifies. Returns how many were disabled (or would be, with `dry_run`)."""
    now = clock.now()
    idle = directory.idle_sandboxes(idle_since(now))
    for tenant_id in idle:
        if dry_run:
            out(f"would disable {tenant_id}")
        else:
            revoked = directory.disable_tenant(tenant_id, now)
            out(f"disabled {tenant_id}: {revoked} key(s) revoked")
    out(f"{len(idle)} idle sandbox Tenant(s){' (dry run)' if dry_run else ''}")
    return len(idle)


def _reason(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("a reason is required")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m api.admin")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-tenant", help="create a Tenant and print its keys")
    create.add_argument("name")
    test_help = (
        "issue test keys (apg_test_) even in production: for the hosted Demo Tenant, whose "
        "keys the Demo runner holds and which takes only test keys (ADR-0031)"
    )
    create.add_argument("--test", action="store_true", help=test_help)
    key = commands.add_parser("create-key", help="issue another API key for a Tenant")
    key.add_argument("--tenant", required=True)
    key.add_argument("--scopes", required=True, type=_scope_list)
    key.add_argument("--agent", help="bind the key to this Agent (an agent_id of the Tenant)")
    key.add_argument("--test", action="store_true", help=test_help)
    user = commands.add_parser(
        "create-console-user", help="add a person who can sign in to the Console"
    )
    user.add_argument("--tenant", required=True)
    user.add_argument("--email", required=True)
    user.add_argument("--role", choices=("owner", "member"), default="owner")
    rep = commands.add_parser("replay", help="re-run a recorded Decision and compare bytes")
    rep.add_argument("audit_record_id")
    rep.add_argument("--tenant", required=True)
    ver = commands.add_parser("verify", help="check a Tenant's Audit chain")
    ver.add_argument("--tenant", required=True)
    vp = commands.add_parser("verify-pack", help="check a Dispute's Evidence packs")
    vp.add_argument("dispute_id")
    vp.add_argument("--tenant", required=True)
    fud = commands.add_parser(
        "fail-unknown-debit",
        help="fail a Payment whose card debit outcome has been unknown for 72 h (ADR-0037)",
    )
    fud.add_argument("payment_id")
    fud.add_argument("--tenant", required=True)
    fud.add_argument(
        "--reason",
        required=True,
        type=_reason,
        help="why, for the Audit record only: e.g. what the rail's support said",
    )
    idle = commands.add_parser(
        "disable-idle-sandboxes",
        help="disable sandbox Tenants with no Decision in 30 days (keys revoked, nothing deleted)",
    )
    idle.add_argument("--dry-run", action="store_true", help="list them; change nothing")
    args = parser.parse_args(argv)

    settings = get_settings()
    store = PostgresStore(create_engine(str(settings.database_url)))
    if args.command == "replay":
        return replay_record(
            store, TenantId(args.tenant), args.audit_record_id, settings.policy_packs_dir, print
        )
    if args.command == "verify":
        return verify_chain(store, TenantId(args.tenant), print)
    if args.command == "disable-idle-sandboxes":
        disable_idle_sandboxes(store, SystemClock(), print, dry_run=args.dry_run)
        return 0
    if args.command == "fail-unknown-debit":
        return fail_unknown_debit_command(
            store,
            build_rails(settings, store),
            TenantId(args.tenant),
            args.payment_id,
            args.reason,
            SystemClock(),
            print,
        )
    if args.command == "verify-pack":
        return verify_pack_command(
            store, TenantId(args.tenant), args.dispute_id, settings.policy_packs_dir, print
        )
    if args.command == "create-console-user":
        made = create_console_user(
            store, TenantId(args.tenant), args.email, args.role, SystemClock()
        )
        if made is None:
            print(f"No Tenant {args.tenant}, or {args.email} isn't an email or is already a user.")
            return NOT_FOUND
        print(f"console user {made.user_id} ({made.role}): {made.email}")
        return 0
    live = settings.env == "production" and not args.test
    if args.command == "create-key":
        issued = create_key(
            store,
            TenantId(args.tenant),
            args.scopes,
            live=live,
            clock=SystemClock(),
            agent_id=None if args.agent is None else AgentId(args.agent),
        )
        if issued is None:
            print(f"No Tenant {args.tenant}, or it has no Agent {args.agent}.")
            return NOT_FOUND
        print(f"api_key ({_label(args.scopes)}): {issued}")
        print("Store the key now; it is not shown again.")
        return 0
    tenant_id, agent_key, tenant_key = create_tenant(
        store, args.name, live=live, clock=SystemClock()
    )
    print(f"tenant_id: {tenant_id}")
    print(f"agent_key ({_label(AGENT_SCOPES)}): {agent_key}")
    print(f"tenant_key ({_label(TENANT_SCOPES)}): {tenant_key}")
    print("Give Agents only the agent key. Store both now; they are not shown again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
