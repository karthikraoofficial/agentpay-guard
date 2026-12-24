"""The EmailSender port (#383): an SMTP adapter, an in-memory one for tests, and a stand-in
for when no mail server is set. A failed send is reported to the caller, and nothing about a
message (its body holds links) or the credentials is ever logged."""

import logging
import smtplib
from email.message import EmailMessage as MimeMessage
from typing import Any, ClassVar

import pytest
from pydantic import SecretStr

from adapters.email.smtp import SmtpEmailSender, UnconfiguredEmailSender, email_sender
from adapters.memory.email import InMemoryEmailSender
from api.main import create_app
from core.ports import EmailMessage, EmailNotSent
from core.settings import Settings
from tests.conftest import make_settings

MESSAGE = EmailMessage(
    to="asha@example.com",
    subject="Your sign-in link",
    body="Open https://app.example/console#tok_SECRETLINK to sign in.",
)


class FakeSmtp:
    """A stand-in for smtplib.SMTP that records what the adapter did with it."""

    instances: ClassVar[list["FakeSmtp"]] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.calls: list[str] = []
        self.sent: list[MimeMessage] = []
        self.fail: Exception | None = None
        FakeSmtp.instances.append(self)

    def __enter__(self) -> "FakeSmtp":
        return self

    def __exit__(self, *_: object) -> None:
        self.calls.append("quit")

    def starttls(self, **_: Any) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login:{user}")

    def send_message(self, message: MimeMessage) -> None:
        if self.fail:
            raise self.fail
        self.sent.append(message)


@pytest.fixture(autouse=True)
def _fresh() -> None:
    FakeSmtp.instances.clear()


def _settings(**overrides: Any) -> Settings:
    return make_settings(
        smtp_host="smtp.example.com",
        smtp_from="Guard <noreply@example.com>",
        smtp_username="mailer",
        smtp_password=SecretStr("hunter2-do-not-print"),
        **overrides,
    )


def test_the_in_memory_sender_records_what_was_sent() -> None:
    sender = InMemoryEmailSender()

    sender.send(MESSAGE)

    assert sender.sent == [MESSAGE]


def test_the_in_memory_sender_can_fail_like_a_real_one() -> None:
    sender = InMemoryEmailSender(fail=True)

    with pytest.raises(EmailNotSent):
        sender.send(MESSAGE)
    assert sender.sent == []


def test_smtp_sends_with_tls_and_login_from_the_configured_address() -> None:
    sender = SmtpEmailSender(_settings(), connect=FakeSmtp)

    sender.send(MESSAGE)

    [smtp] = FakeSmtp.instances
    assert (smtp.host, smtp.port) == ("smtp.example.com", 587)
    assert smtp.calls == ["starttls", "login:mailer", "quit"]
    [sent] = smtp.sent
    assert sent["To"] == "asha@example.com" and sent["Subject"] == "Your sign-in link"
    assert sent["From"] == "Guard <noreply@example.com>"
    assert "tok_SECRETLINK" in sent.get_content()


def test_smtp_without_credentials_or_tls_skips_them() -> None:
    settings = make_settings(smtp_host="localhost", smtp_from="a@example.com", smtp_starttls=False)

    SmtpEmailSender(settings, connect=FakeSmtp).send(MESSAGE)

    assert FakeSmtp.instances[0].calls == ["quit"]


@pytest.mark.parametrize("error", [smtplib.SMTPException("550 no"), OSError("refused")])
def test_a_failed_send_is_reported_and_names_only_the_kind_of_failure(error: Exception) -> None:
    def connect(host: str, port: int, timeout: float) -> FakeSmtp:
        smtp = FakeSmtp(host, port, timeout)
        smtp.fail = error
        return smtp

    with pytest.raises(EmailNotSent) as raised:
        SmtpEmailSender(_settings(), connect=connect).send(MESSAGE)

    text = str(raised.value)
    assert type(error).__name__ in text
    assert "hunter2" not in text and "tok_SECRETLINK" not in text and "asha@" not in text


def test_nothing_about_a_message_or_the_credentials_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        SmtpEmailSender(_settings(), connect=FakeSmtp).send(MESSAGE)
        with pytest.raises(EmailNotSent):
            InMemoryEmailSender(fail=True).send(MESSAGE)

    logged = caplog.text
    assert "tok_SECRETLINK" not in logged and "hunter2" not in logged and "asha@" not in logged


@pytest.mark.parametrize(
    "field", [{"to": "a@example.com\r\nBcc: x@example.com"}, {"subject": "Hi\nBcc: x@example.com"}]
)
def test_a_message_cannot_carry_a_header_injection(field: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="line break"):
        EmailMessage(**{"to": "a@example.com", "subject": "Hi", "body": "x", **field})


def test_a_message_needs_one_plausible_recipient() -> None:
    with pytest.raises(ValueError, match="recipient"):
        EmailMessage(to="not-an-address", subject="Hi", body="x")


def test_with_no_mail_server_set_a_send_is_refused_not_dropped() -> None:
    sender = email_sender(make_settings())

    assert isinstance(sender, UnconfiguredEmailSender)
    with pytest.raises(EmailNotSent, match="not configured"):
        sender.send(MESSAGE)


def test_a_mail_server_without_a_from_address_is_refused_at_startup() -> None:
    with pytest.raises(ValueError, match="AGENTPAY_SMTP_FROM"):
        make_settings(smtp_host="smtp.example.com")


def test_the_app_starts_without_email_configured() -> None:
    from adapters.memory.unit_of_work import InMemoryUnitOfWork

    app = create_app(make_settings(), store=InMemoryUnitOfWork())

    assert isinstance(app.state.email_sender, UnconfiguredEmailSender)


def test_the_configured_sender_is_the_smtp_one() -> None:
    assert isinstance(email_sender(_settings()), SmtpEmailSender)
