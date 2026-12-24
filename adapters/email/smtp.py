"""EmailSender adapters: SMTP over the standard library, and a stand-in for when no mail
server is set (ADR-0040's neighbour for sign-in, #383). Nothing here logs: a message's body
holds one-time links, and the credentials are secrets. A failure names only the kind of
error, never the recipient, the body or a server's reply."""

import smtplib
from collections.abc import Callable
from email.message import EmailMessage as MimeMessage
from typing import Any

from core.ports import EmailMessage, EmailNotSent, EmailSender
from core.settings import Settings

TIMEOUT_SECONDS = 10.0

# Opens a connection to a mail server: smtplib.SMTP, or a fake in tests.
Connect = Callable[[str, int, float], Any]


def _smtp(host: str, port: int, timeout: float) -> smtplib.SMTP:
    return smtplib.SMTP(host, port, timeout=timeout)


class SmtpEmailSender:
    def __init__(self, settings: Settings, connect: Connect = _smtp) -> None:
        if settings.smtp_host is None or settings.smtp_from is None:
            raise ValueError("SMTP needs AGENTPAY_SMTP_HOST and AGENTPAY_SMTP_FROM")
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._from = settings.smtp_from
        self._starttls = settings.smtp_starttls
        self._username = settings.smtp_username
        self._password = settings.smtp_password
        self._connect = connect

    def send(self, message: EmailMessage) -> None:
        mime = MimeMessage()
        mime["From"] = self._from
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.body)
        try:
            with self._connect(self._host, self._port, TIMEOUT_SECONDS) as server:
                if self._starttls:
                    server.starttls()
                if self._username is not None and self._password is not None:
                    server.login(self._username, self._password.get_secret_value())
                server.send_message(mime)
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailNotSent(type(exc).__name__) from None


class UnconfiguredEmailSender:
    """No mail server is set: every send is refused, so nothing is dropped silently."""

    def send(self, message: EmailMessage) -> None:
        raise EmailNotSent("email is not configured (AGENTPAY_SMTP_HOST)")


def email_sender(settings: Settings) -> EmailSender:
    return UnconfiguredEmailSender() if settings.smtp_host is None else SmtpEmailSender(settings)


_conforms: type[EmailSender] = SmtpEmailSender  # mypy checks the adapters match the port
_conforms_unconfigured: type[EmailSender] = UnconfiguredEmailSender
