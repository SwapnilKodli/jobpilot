"""Email senders. Not tied to Gmail; any provider fits the protocol.

* OutboxSender (MANUAL_ONLY, default): writes the email as a .eml file plus a mailto link.
  You send it from your own mail client and confirm with `jobpilot sent <id>`.
* SmtpSender (AUTOMATED): sends through your own SMTP account after you approve. The
  password (for Gmail: an app password) lives in keyring, never in config or the DB.
* Gmail API with OAuth is a later connector behind the same protocol.
"""

from __future__ import annotations

import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

from jobpilot.security.secrets import ScopedCredentials
from jobpilot.sources.base import AutomationLevel


class SendStatus(StrEnum):
    SENT = "SENT"  # the provider accepted it
    PREPARED = "PREPARED"  # ready for you to send yourself
    FAILED = "FAILED"


class OutgoingEmail(BaseModel):
    model_config = ConfigDict(frozen=True)

    message_ref: str
    to_email: str
    to_name: str
    subject: str
    body: str
    from_email: str
    from_name: str
    in_reply_to: str | None = None


class SendResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: SendStatus
    provider: str
    provider_message_id: str | None = None
    detail: str
    prepared_path: str | None = None


class EmailSender(Protocol):
    name: str
    automation: AutomationLevel

    def send(self, email: OutgoingEmail) -> SendResult: ...


def build_message(email: OutgoingEmail, domain: str = "jobpilot.local") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((email.from_name, email.from_email))
    msg["To"] = formataddr((email.to_name, email.to_email))
    msg["Subject"] = email.subject
    msg["Message-ID"] = make_msgid(domain=domain)
    if email.in_reply_to:
        msg["In-Reply-To"] = email.in_reply_to
        msg["References"] = email.in_reply_to
    msg.set_content(email.body)
    return msg


class OutboxSender:
    name = "outbox"
    automation = AutomationLevel.MANUAL_ONLY

    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def send(self, email: OutgoingEmail) -> SendResult:
        self._dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", f"{email.to_name}-{email.subject}".lower()).strip("-")[
            :60
        ]
        path = self._dir / f"{slug}-{email.message_ref[-6:]}.eml"
        msg = build_message(email)
        path.write_bytes(bytes(msg))
        mailto = f"mailto:{email.to_email}?subject={quote(email.subject)}&body={quote(email.body)}"
        path.with_suffix(".mailto.txt").write_text(mailto + "\n", encoding="utf-8")
        return SendResult(
            status=SendStatus.PREPARED,
            provider=self.name,
            provider_message_id=str(msg["Message-ID"]),
            detail=(
                f"written to {path.name}; send it yourself, "
                f"then run `jobpilot done E-{email.message_ref[-6:]}`"
            ),
            prepared_path=str(path),
        )


class SmtpSender:
    name = "smtp"
    automation = AutomationLevel.AUTOMATED

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password_secret: str,
        credentials: ScopedCredentials,
        smtp_factory: type[smtplib.SMTP_SSL] = smtplib.SMTP_SSL,
    ) -> None:
        self._host, self._port, self._user = host, port, username
        self._secret = password_secret
        self._credentials = credentials
        self._factory = smtp_factory

    def send(self, email: OutgoingEmail) -> SendResult:
        msg = build_message(email, domain=email.from_email.split("@")[-1])
        try:
            password = self._credentials.get(self._secret)
            with self._factory(
                self._host, self._port, context=ssl.create_default_context(), timeout=30
            ) as smtp:
                smtp.login(self._user, password)
                smtp.send_message(msg)
        except Exception as exc:  # report the type only; never the credential
            return SendResult(
                status=SendStatus.FAILED, provider=self.name, detail=f"{type(exc).__name__}"
            )
        return SendResult(
            status=SendStatus.SENT,
            provider=self.name,
            provider_message_id=str(msg["Message-ID"]),
            detail=f"sent via {self._host}",
        )
