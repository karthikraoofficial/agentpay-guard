"""An EmailSender that keeps what it is asked to send, for tests (#383)."""

from dataclasses import dataclass, field

from core.ports import EmailMessage, EmailNotSent


@dataclass
class InMemoryEmailSender:
    fail: bool = False
    sent: list[EmailMessage] = field(default_factory=list)

    def send(self, message: EmailMessage) -> None:
        if self.fail:
            raise EmailNotSent("InMemoryEmailSender was told to fail")
        self.sent.append(message)
