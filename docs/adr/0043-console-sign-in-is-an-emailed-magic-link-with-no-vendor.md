# Console sign-in is an emailed one-time link, with no password and no identity vendor

The Console (the web app where a company's people manage keys, Agents and the webhook) needs people to sign in. We use a **magic link**: the person asks for a link by email, and the link, used once, starts a session. There are no passwords, and no third-party identity service.

## How it works

- `console_users`: `tenant_id`, `user_id`, `email` (unique across all Tenants, stored lower case), `role` (`owner` or `member`). One email is one user in one Tenant, which is also what makes sign-in by email unambiguous.
- `POST /v1/console/sign-in {email}` always answers `202` with the same body, whether or not the email is a user. For a user it stores the **hash** of a random 256-bit token (expires in 15 minutes) and emails the link `<web origin>/console/verify#token=...`. The token is in the URL fragment, so it isn't sent to any server until the page posts it, and isn't in access logs. A newer link revokes the user's older unused ones. The email goes out after the response is sent, so a known email isn't slower than an unknown one, and a failing mail server doesn't change the answer.
- `POST /v1/console/session {token}` uses the link once (one atomic update that checks unused, unrevoked and unexpired) and returns a session token. Used, expired, replaced, malformed and unknown links all give the same `401 CONSOLE_LINK_INVALID`.
- A session token starts `cs_` and is sent as `Console-Session`. Only its hash is stored. It lasts `AGENTPAY_CONSOLE_SESSION_HOURS` (12) and can be ended with `POST /v1/console/sign-out`. The API-key check reads only `Authorization: Bearer apg_...` and the session check reads only `Console-Session`, so a session is never an API key and a key is never a session.
- Sign-in is limited to 5 requests per email per 15 minutes and 20 per client address per hour, in the API process (as the webhook ping limit is), counted for unknown emails too, so the limit doesn't reveal which emails exist.
- CORS for the new prefix is for the web origin only, with `Console-Session` allowed as a header.
- No Idempotency-Key on these three routes: each is a sign-in step that is safe to repeat, and a link works once anyway. This is the only place a `POST` doesn't take one.

## Why not a password or a vendor

A password means storing and resetting secrets and defending a login form. A vendor (an identity service) is a dependency every integrator inherits, a place user emails live outside our control, and something the hosted demo must be provisioned with before it works. The Consent link already proves the pattern: a high-entropy token, hashed at rest, short lived, single use. The cost is that sign-in depends on a working mail server (#383) and on the person's mailbox being theirs. That is accepted; an organisation that wants single sign-on can ask for it later.

## What this does not do

It gives a session, not permission: what a signed-in person may do is decided by the routes that read the session (#386, #387). A user can be created only by an operator (`api.admin create-console-user`) until self-serve signup (#386) does it.
