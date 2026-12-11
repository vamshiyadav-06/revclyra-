"""Reading administrator replies to approval emails.

A reply can decide an update only when every check passes:
  * it is not an automatic reply, and its Message-ID was never processed before (replay);
  * the receiving mail server (KI_EMAIL_TRUSTED_AUTHSERV_ID) reports dmarc=pass, or dkim=pass for the sender's domain;
  * the sender is a configured admin recipient AND an active administrator account;
  * In-Reply-To/References name the Message-ID of the approval email sent to that same address (the reply reference,
    random and known only to that mailbox), which is unexpired and unused;
  * the subject names the same update reference;
  * the reference was issued for the update's current revision, and the update still waits for a decision;
  * the newly written text (quotes, signatures and forwarded parts removed) is exactly one known command.
Anything else is refused or ignored; nothing in an email is ever executed. Decisions go through approval.decide()."""
from __future__ import annotations

import email
import email.policy
import re
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from typing import List, Optional, Tuple

from backend.app.config import settings

APPROVE = "approve"
REJECT = "reject"
HOLD = "hold"
DETAILS = "details"
STATUS = "status"
COMMANDS = {
    "OK": APPROVE, "OK CONTINUE": APPROVE, "APPROVE": APPROVE,
    "REJECT": REJECT, "HOLD": HOLD, "DETAILS": DETAILS, "STATUS": STATUS,
}
_REF = re.compile(r"\bBRIM-UPD-\d{4,}\b")
_QUOTE_HEADERS = (
    re.compile(r"^\s*On .{3,200}wrote:\s*$", re.IGNORECASE),
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}", re.IGNORECASE),
    re.compile(r"^\s*-{2,}\s*Forwarded message\s*-{2,}", re.IGNORECASE),
    re.compile(r"^\s*Begin forwarded message:", re.IGNORECASE),
    re.compile(r"^\s*(From|Sent|To|Subject|Date):\s", re.IGNORECASE),
    re.compile(r"^\s*_{5,}\s*$"),
    re.compile(r"^\s*Sent from my ", re.IGNORECASE),
    re.compile(r"^\s*Get Outlook for ", re.IGNORECASE),
)
_SIGNATURE = re.compile(r"^-- ?$")


@dataclass
class ParsedReply:
    message_id: str
    sender: str
    subject: str
    references: List[str]
    auto_reply: bool
    authenticated: bool
    auth_reason: str
    new_text: str
    command: Optional[str]
    command_problem: Optional[str]
    update_refs: List[str] = field(default_factory=list)


def is_auto_reply(msg: EmailMessage) -> bool:
    auto = (msg.get("Auto-Submitted") or "no").strip().lower()
    if auto != "no":
        return True
    if msg.get("X-Autoreply") or msg.get("X-Autorespond") or msg.get("X-Auto-Response-Suppress") == "All":
        return True
    precedence = (msg.get("Precedence") or "").strip().lower()
    if precedence in ("bulk", "junk", "list", "auto_reply"):
        return True
    return bool(msg.get("List-Id") or msg.get("List-Unsubscribe"))


def _auth_results(msg: EmailMessage) -> List[str]:
    return [str(v) for v in msg.get_all("Authentication-Results") or []]


def sender_authenticated(msg: EmailMessage, sender: str, trusted_authserv_id: str) -> Tuple[bool, str]:
    """Reads only the topmost Authentication-Results header written by the trusted receiving server (a sender can
    add fake ones further down, but cannot place one above what the receiving server prepends)."""
    if not trusted_authserv_id:
        return False, "NO_TRUSTED_AUTHSERV_ID"
    domain = sender.rsplit("@", 1)[-1].lower()
    for header in _auth_results(msg):
        authserv = header.split(";", 1)[0].strip().split()[0].lower() if header.strip() else ""
        if authserv != trusted_authserv_id.lower():
            continue
        text = header.lower()
        if re.search(r"\bdmarc=pass\b", text):
            return True, "DMARC_PASS"
        for match in re.finditer(r"\bdkim=pass\b[^;]*?header\.(?:d|i)=@?([a-z0-9.\-]+)", text):
            signer = match.group(1)
            if signer == domain or domain.endswith("." + signer):
                return True, "DKIM_ALIGNED_PASS"
        return False, "AUTHENTICATION_NOT_PASSED"
    return False, "NO_TRUSTED_AUTHENTICATION_RESULTS"


def _plain_text(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    if part is None or part.get_content_type() != "text/plain":
        return ""  # HTML-only replies are not interpreted (no guessing what the visible text was)
    try:
        return part.get_content()
    except (LookupError, ValueError):
        return ""


def new_text_of(body: str) -> str:
    """The text the sender wrote now: everything before the first quoted, forwarded or signature block."""
    kept = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        if line.lstrip().startswith(">") or _SIGNATURE.match(line) or any(p.match(line) for p in _QUOTE_HEADERS):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def parse_command(new_text: str) -> Tuple[Optional[str], Optional[str]]:
    """(command, problem). The new text must be exactly one command line; anything more is ambiguous."""
    lines = [line.strip() for line in new_text.split("\n") if line.strip()]
    if not lines:
        return None, "EMPTY_REPLY"
    if len(lines) > 1:
        return None, "AMBIGUOUS_REPLY"
    word = re.sub(r"[\s—–\-]+", " ", lines[0]).strip().rstrip(".!").strip().upper()
    if word in COMMANDS:
        return COMMANDS[word], None
    return None, "UNKNOWN_COMMAND"


def parse(raw: bytes) -> Optional[ParsedReply]:
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:
        return None
    message_id = (msg.get("Message-ID") or "").strip()
    sender_addresses = getaddresses(msg.get_all("From") or [])
    sender = sender_addresses[0][1].strip().lower() if len(sender_addresses) == 1 else ""
    if not message_id or not sender:
        return None
    references = re.findall(r"<[^<>\s]+>", f"{msg.get('In-Reply-To') or ''} {msg.get('References') or ''}")
    subject = str(msg.get("Subject") or "")[:300]
    authenticated, reason = sender_authenticated(msg, sender, settings.KI_EMAIL_TRUSTED_AUTHSERV_ID)
    text = new_text_of(_plain_text(msg))
    command, problem = parse_command(text)
    return ParsedReply(message_id=message_id, sender=sender, subject=subject, references=references,
                       auto_reply=is_auto_reply(msg), authenticated=authenticated, auth_reason=reason,
                       new_text=text[:500], command=command, command_problem=problem,
                       update_refs=sorted(set(_REF.findall(subject))))


def sender_address(raw_from: str) -> str:
    return parseaddr(raw_from or "")[1].strip().lower()
