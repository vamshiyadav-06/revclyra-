"""Email transport for Knowledge Intelligence: SMTP to send, IMAP to read replies (Python standard library only).

SMTP alone cannot receive replies, so the provider pairs it with an IMAP mailbox. Credentials come only from the
environment (KI_EMAIL_*) and are never logged; errors are reported as short codes. Works with any mailbox offering
SMTP submission and IMAP with password or app-password login (e.g. Gmail with an app password). Mailboxes that only
allow OAuth for IMAP (Microsoft 365) need a Graph or XOAUTH2 provider, which is not implemented here."""
from __future__ import annotations

import hashlib
import imaplib
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate
from typing import List, Optional

from backend.app.config import settings


def message_id_hash(message_id: str) -> str:
    value = (message_id or "").strip().strip("<>").strip().lower()
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass
class RawInbound:
    uid: str
    data: bytes


class EmailError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class DisabledProvider:
    name = "disabled"

    def configured(self) -> bool:
        return False

    def send(self, **_kwargs) -> None:
        raise EmailError("EMAIL_DISABLED")

    def fetch_unseen(self, limit: int = 25) -> List[RawInbound]:
        return []

    def mark_seen(self, uid: str) -> None:
        return None

    def check(self) -> str:
        return "disabled"


class SmtpImapProvider:
    name = "smtp_imap"

    def configured(self) -> bool:
        return bool(settings.KI_EMAIL_FROM and settings.KI_EMAIL_SMTP_HOST and settings.KI_EMAIL_IMAP_HOST
                    and settings.KI_EMAIL_USERNAME and settings.KI_EMAIL_PASSWORD)

    def _smtp(self) -> smtplib.SMTP:
        context = ssl.create_default_context()
        timeout = settings.KI_EMAIL_TIMEOUT_SECONDS
        try:
            if settings.KI_EMAIL_SMTP_SECURITY == "ssl":
                client = smtplib.SMTP_SSL(settings.KI_EMAIL_SMTP_HOST, settings.KI_EMAIL_SMTP_PORT, timeout=timeout,
                                          context=context)
            else:
                client = smtplib.SMTP(settings.KI_EMAIL_SMTP_HOST, settings.KI_EMAIL_SMTP_PORT, timeout=timeout)
                client.starttls(context=context)  # never send credentials in the clear
            client.login(settings.KI_EMAIL_USERNAME, settings.KI_EMAIL_PASSWORD)
            return client
        except smtplib.SMTPAuthenticationError:
            raise EmailError("SMTP_AUTH_FAILED") from None
        except (smtplib.SMTPException, OSError):
            raise EmailError("SMTP_UNAVAILABLE") from None

    def send(self, *, recipient: str, subject: str, body: str, message_id: str,
             in_reply_to: Optional[str] = None) -> None:
        if not self.configured():
            raise EmailError("EMAIL_NOT_CONFIGURED")
        msg = EmailMessage()
        msg["From"] = settings.KI_EMAIL_FROM
        msg["To"] = recipient
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=False)
        msg["Message-ID"] = message_id
        msg["Auto-Submitted"] = "auto-generated"  # well-behaved auto-responders will not answer it
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        msg.set_content(body)
        client = self._smtp()
        try:
            client.send_message(msg)
        except smtplib.SMTPRecipientsRefused:
            raise EmailError("SMTP_RECIPIENT_REFUSED") from None
        except (smtplib.SMTPException, OSError):
            raise EmailError("SMTP_SEND_FAILED") from None
        finally:
            try:
                client.quit()
            except (smtplib.SMTPException, OSError):
                pass

    def _imap(self) -> imaplib.IMAP4_SSL:
        try:
            client = imaplib.IMAP4_SSL(settings.KI_EMAIL_IMAP_HOST, settings.KI_EMAIL_IMAP_PORT,
                                       ssl_context=ssl.create_default_context(),
                                       timeout=settings.KI_EMAIL_TIMEOUT_SECONDS)
            client.login(settings.KI_EMAIL_USERNAME, settings.KI_EMAIL_PASSWORD)
            status, _ = client.select(settings.KI_EMAIL_IMAP_FOLDER)
            if status != "OK":
                raise EmailError("IMAP_FOLDER_UNAVAILABLE")
            return client
        except imaplib.IMAP4.error:
            raise EmailError("IMAP_AUTH_FAILED") from None
        except OSError:
            raise EmailError("IMAP_UNAVAILABLE") from None

    def fetch_unseen(self, limit: int = 25) -> List[RawInbound]:
        if not self.configured():
            return []
        client = self._imap()
        try:
            status, data = client.uid("search", None, "UNSEEN")
            if status != "OK":
                raise EmailError("IMAP_SEARCH_FAILED")
            uids = (data[0] or b"").split()[:limit]
            messages = []
            for uid in uids:
                # BODY.PEEK leaves the message unread until it has been processed (mark_seen).
                status, parts = client.uid("fetch", uid, "(BODY.PEEK[])")
                if status == "OK" and parts and isinstance(parts[0], tuple):
                    messages.append(RawInbound(uid=uid.decode(), data=parts[0][1]))
            return messages
        except (imaplib.IMAP4.error, OSError):
            raise EmailError("IMAP_FETCH_FAILED") from None
        finally:
            try:
                client.logout()
            except (imaplib.IMAP4.error, OSError):
                pass

    def mark_seen(self, uid: str) -> None:
        client = self._imap()
        try:
            client.uid("store", uid.encode(), "+FLAGS", "(\\Seen)")
        except (imaplib.IMAP4.error, OSError):
            raise EmailError("IMAP_STORE_FAILED") from None
        finally:
            try:
                client.logout()
            except (imaplib.IMAP4.error, OSError):
                pass

    def check(self) -> str:
        if not self.configured():
            return "not_configured"
        try:
            self._smtp().quit()
            self._imap().logout()
        except EmailError as exc:
            return exc.code
        except (smtplib.SMTPException, imaplib.IMAP4.error, OSError):
            return "CHECK_FAILED"
        return "ok"


_override = None


def set_provider(provider) -> None:
    """Tests and fixtures replace the transport; None restores the configured one."""
    global _override
    _override = provider


def get_provider():
    if _override is not None:
        return _override
    if settings.KI_EMAIL_PROVIDER == "smtp_imap":
        return SmtpImapProvider()
    return DisabledProvider()
