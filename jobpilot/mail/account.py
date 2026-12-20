"""Mailbox connection: IMAP (read, never marks anything as read) + SMTP (send).

Password = an *app password* (Gmail/Outlook/iCloud/Yahoo all offer them). It lives in the macOS
Keychain under service "jobpilot-mail" — never in profile.yml, never in the repo, never logged.
On Linux, set JOBPILOT_MAIL_PASSWORD instead.
"""
from __future__ import annotations

import imaplib
import os
import smtplib
import ssl
import subprocess
import sys
from dataclasses import dataclass

SERVICE = "jobpilot-mail"

PROVIDERS = {
    "gmail.com": ("imap.gmail.com", "smtp.gmail.com", 465),
    "googlemail.com": ("imap.gmail.com", "smtp.gmail.com", 465),
    "outlook.com": ("outlook.office365.com", "smtp-mail.outlook.com", 587),
    "hotmail.com": ("outlook.office365.com", "smtp-mail.outlook.com", 587),
    "live.com": ("outlook.office365.com", "smtp-mail.outlook.com", 587),
    "icloud.com": ("imap.mail.me.com", "smtp.mail.me.com", 587),
    "me.com": ("imap.mail.me.com", "smtp.mail.me.com", 587),
    "yahoo.com": ("imap.mail.yahoo.com", "smtp.mail.yahoo.com", 465),
    "fastmail.com": ("imap.fastmail.com", "smtp.fastmail.com", 465),
    "proton.me": ("127.0.0.1", "127.0.0.1", 1025),   # Proton Mail Bridge
}

APP_PASSWORD_HELP = {
    "gmail.com": "Google Account → Security → 2-Step Verification (turn on) → App passwords → create one named JobPilot",
    "outlook.com": "account.microsoft.com → Security → Advanced security options → App passwords",
    "icloud.com": "appleid.apple.com → Sign-In and Security → App-Specific Passwords",
    "yahoo.com": "Yahoo Account Security → Generate app password",
}


class MailError(Exception):
    pass


@dataclass
class Account:
    address: str
    imap_host: str
    smtp_host: str
    smtp_port: int

    @classmethod
    def from_profile(cls, profile) -> "Account":
        e = profile.email
        addr = (e.address or profile.candidate.email).strip()
        domain = addr.rsplit("@", 1)[-1].lower()
        imap_h, smtp_h, port = PROVIDERS.get(domain, ("", "", 0))
        acct = cls(addr, e.imap_host or imap_h, e.smtp_host or smtp_h, e.smtp_port or port)
        if not (acct.imap_host and acct.smtp_host and acct.smtp_port):
            raise MailError(f"Unknown mail provider for {domain}: set email.imap_host, smtp_host, smtp_port in profile.yml")
        return acct

    # ---- secrets
    def password(self) -> str:
        if os.environ.get("JOBPILOT_MAIL_PASSWORD"):
            return os.environ["JOBPILOT_MAIL_PASSWORD"]
        if sys.platform == "darwin":
            r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", self.address, "-w"],
                               capture_output=True, text=True, timeout=15)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        raise MailError("No mail password saved. Run `jobpilot email setup`.")

    def save_password_interactive(self) -> None:
        """macOS asks for the password itself (typed hidden into Terminal; it never passes through JobPilot's output)."""
        if sys.platform != "darwin":
            raise MailError("On Linux, export JOBPILOT_MAIL_PASSWORD instead.")
        # `-w` as the LAST argument makes `security` prompt for the password interactively.
        r = subprocess.run(["security", "add-generic-password", "-U", "-s", SERVICE, "-a", self.address,
                            "-l", "JobPilot mail", "-w"])
        if r.returncode != 0:
            raise MailError("Keychain did not save the password.")

    # ---- connections
    def imap(self) -> imaplib.IMAP4:
        try:
            if self.imap_host == "127.0.0.1":
                m = imaplib.IMAP4(self.imap_host, 1143)
            else:
                m = imaplib.IMAP4_SSL(self.imap_host, 993, ssl_context=ssl.create_default_context(), timeout=30)
            m.login(self.address, self.password())
            return m
        except (imaplib.IMAP4.error, OSError) as e:
            raise MailError(f"IMAP login to {self.imap_host} failed: {_clean(e)}") from e

    def smtp(self) -> smtplib.SMTP:
        try:
            ctx = ssl.create_default_context()
            if self.smtp_port == 465:
                s = smtplib.SMTP_SSL(self.smtp_host, 465, context=ctx, timeout=30)
            else:
                s = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=30)
                s.starttls(context=ctx)
            s.login(self.address, self.password())
            return s
        except (smtplib.SMTPException, OSError) as e:
            raise MailError(f"SMTP login to {self.smtp_host} failed: {_clean(e)}") from e


def _clean(e: Exception) -> str:
    msg = str(e)
    return msg.replace("b'", "").replace("'", "")[:200]


def help_for(address: str) -> str:
    d = address.rsplit("@", 1)[-1].lower()
    d = {"googlemail.com": "gmail.com", "hotmail.com": "outlook.com", "live.com": "outlook.com", "me.com": "icloud.com"}.get(d, d)
    return APP_PASSWORD_HELP.get(d, "Create an app password in your mail provider's security settings.")
