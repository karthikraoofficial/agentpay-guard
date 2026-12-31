# An email outage

The API can't send Console sign-in links, so nobody can sign up or sign in to the Console. The links go out over SMTP with `AGENTPAY_SMTP_*` (#383). The hosted demo sends through Gmail with an App Password. API keys, Decisions and Payments don't send email, so they keep working.

## How you'd notice

- **The alert (ADR-0026).** On the hosted demo, Grafana Cloud emails it. The threshold is in `infra/grafana/alert-rules.yaml`.
  - **Email: sign-in links not sent:** in the last 15 minutes, a Console sign-in or signup email failed to send.
- **People don't get their link.** `POST /v1/console/sign-in` and `POST /v1/console/signup` still answer `202`, as they must whether or not the email exists. So the caller never sees the failure, and the person just waits for an email that doesn't come.
- **The API log.** Each failed send logs a warning with the reason, which is the exception class name from the adapter. It never includes the address or the link:

  ```bash
  $C logs --since 1h api | grep "sign-in email not sent"
  # SMTPAuthenticationError    the username or App Password is wrong or was revoked
  # SMTPSenderRefused, SMTPDataError    Gmail refused the message, often its daily sending limit
  # TimeoutError, OSError    smtp.gmail.com:587 unreachable from the VM
  # email is not configured    AGENTPAY_SMTP_HOST isn't set
  ```

## What already happens

- **The answer doesn't change.** The caller still gets `202`.
- **The link is still stored.** It expires unused after 15 minutes.
- **Asking again is safe.** A new request makes a new link that replaces the old one. Sign-in requests are limited to 5 per email, so people can retry a few times.
- **Nothing else depends on email.** Agents, Decisions, Consent links and webhooks are unaffected.

## What to do

1. **Test the login from the API container.** This logs in and sends nothing, and it prints only the result:

   ```bash
   $C exec -T api python -c "
   import smtplib; from core.settings import get_settings; s = get_settings()
   with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=10) as m:
       m.starttls(); m.login(s.smtp_username, s.smtp_password.get_secret_value()); print('LOGIN OK')"
   ```

2. **If the login fails with `SMTPAuthenticationError`, fix the credentials.** Changing the Google account's password revokes its App Passwords, and so does turning 2-Step Verification off.
   - Make a new App Password at https://myaccount.google.com/apppasswords.
   - In `.env`, replace `AGENTPAY_SMTP_PASSWORD`, keeping `AGENTPAY_SMTP_USERNAME` as the Gmail address.
   - Restart the API with `$C up -d api worker`. Never paste the password into a ticket or a chat.
3. **If the login works but sends are refused,** Gmail's daily sending limit is the likely cause (about 500 a day). It resets within 24 hours. Lower `AGENTPAY_SIGNUPS_PER_DAY` if signups are the reason.
4. **If the connection times out,** check that the VM can reach `smtp.gmail.com` on port 587: `$C exec -T api python -c "import socket; socket.create_connection(('smtp.gmail.com', 587), 5); print('ok')"`.

## When it's over

- A fresh sign-in request reaches your inbox.
- The log shows no new "sign-in email not sent" lines.
- The alert clears once 15 minutes pass with no failed send.
