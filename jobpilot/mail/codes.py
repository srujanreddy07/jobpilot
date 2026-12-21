"""Read a one-time application code (e.g. Greenhouse's 8-character "security code") from your inbox.

Read-only: messages are fetched with BODY.PEEK, so nothing is marked as read, moved or deleted.
Only messages that arrived after the Submit click and mention a security/verification code are looked at.
"""
from __future__ import annotations

import email
import email.policy
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from .inbox import _body_text

_CODE_MAIL = re.compile(r"(security|verification|confirmation|one[- ]time) code|verify your (email|application)", re.I)
# "…paste this code into the security code field on your application: Ab3dE9xQ"
_CODE = re.compile(r"(?:code|passcode)\b[^\n]{0,90}?(?::|\bis\b)\s*\**\s*([A-Za-z0-9]{6,10})\b"
                   r"|(?:code|passcode)\b[^\n]{0,90}\n\s*\**\s*([A-Za-z0-9]{6,10})\s*\**\s*(?:\n|$)", re.I)
_NOT_CODES = {"security", "verification", "application", "applying", "submit", "field", "below", "please"}


def extract_code(subject: str, body: str) -> str | None:
    """The code in a verification email, or None. Must contain a digit or mixed case (not a plain word)."""
    if not _CODE_MAIL.search(subject + "\n" + body):
        return None
    for m in _CODE.finditer(body):
        c = m.group(1) or m.group(2)
        if c.lower() in _NOT_CODES:
            continue
        if re.search(r"\d", c) or (re.search(r"[a-z]", c) and re.search(r"[A-Z]", c)) or c.isupper():
            return c
    return None


def wait_for_emailed_code(account, since: datetime, minutes: float = 3, poll_s: float = 5, imap=None) -> str | None:
    """Poll INBOX for a code email that arrived after `since`; return the newest code found."""
    deadline = time.time() + minutes * 60
    day = (since - timedelta(days=1)).strftime("%d-%b-%Y")
    while time.time() < deadline:
        m = imap or account.imap()
        try:
            m.select("INBOX", readonly=True)
            typ, data = m.search(None, f'(SINCE "{day}")')
            ids = (data[0] or b"").split()[-25:]
            best = None
            for i in reversed(ids):
                typ, msg_data = m.fetch(i, "(BODY.PEEK[])")
                raw = next((part[1] for part in msg_data if isinstance(part, tuple)), None)
                if not raw:
                    continue
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                try:
                    when = parsedate_to_datetime(msg.get("Date"))
                    when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError):
                    continue
                if when < since - timedelta(seconds=30):
                    continue
                code = extract_code(str(msg.get("Subject", "")), _body_text(msg))
                if code:
                    best = code
                    break
            if best:
                return best
        finally:
            if imap is None:
                try:
                    m.logout()
                except Exception:  # noqa: BLE001
                    pass
        time.sleep(poll_s)
    return None
