"""Sends the packing list Excel by email through the company mail server (SMTP, e.g. Office 365).

Settings in .env (the same names PAF and the Access Portal use):
  SMTP_HOST=smtp.office365.com   SMTP_PORT=587   SMTP_USE_TLS=true
  SMTP_USER=mailbox@pahtama.com  SMTP_PASSWORD=...  SMTP_FROM=Local Order Verification <mailbox@pahtama.com>
SMTP_HOST empty = email is not set up (the Send email form says so). Port 465 uses SSL from the start.
"""
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import getaddresses, make_msgid
from typing import Iterable, List, Optional, Union

from . import config

_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
                    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*\.[A-Za-z]{2,}$")
XLSX = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class MailError(Exception):
    """The mail server could not be reached or refused the message."""


def enabled() -> bool:
    return bool(config.SMTP_HOST)


def sender() -> str:
    return config.SMTP_FROM or config.SMTP_USER


def parse_addresses(value: Union[str, Iterable[str], None]) -> List[str]:
    """'a@x.com, b@x.com; Name <c@x.com>' -> ['a@x.com', 'b@x.com', 'c@x.com'] (no duplicates).

    Raises ValueError naming the entries that are not email addresses.
    """
    text = value if isinstance(value, str) else ", ".join(value or [])
    parts = [p.strip() for p in re.split(r"[,;\n]+", text) if p.strip()]
    out, bad = [], []
    for part in parts:
        addr = getaddresses([part])[0][1].strip() if "<" in part else part
        if not _EMAIL.match(addr):
            bad.append(part)
        elif addr.lower() not in {a.lower() for a in out}:
            out.append(addr)
    if bad:
        raise ValueError(f"Not an email address: {', '.join(bad)}")
    return out


def build_message(to: List[str], cc: List[str], subject: str, text: str, html_body: str,
                  filename: str, data: bytes, reply_to: Optional[str] = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender()
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to     # replies go to the person who sent it, not the system mailbox
    msg["Subject"] = subject
    domain = sender().rsplit("@", 1)[-1].strip("> ") or None
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    msg.add_attachment(data, maintype=XLSX[0], subtype=XLSX[1], filename=filename)
    return msg


def send(msg: EmailMessage, recipients: List[str]) -> None:
    """Send through the configured SMTP server (blocking: call it from a thread)."""
    context = ssl.create_default_context()
    try:
        if config.SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=30, context=context)
        else:
            server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30)
        with server:
            server.ehlo()
            if config.SMTP_PORT != 465 and config.SMTP_USE_TLS:
                server.starttls(context=context)
                server.ehlo()
            if config.SMTP_USER:
                server.login(config.SMTP_USER, config.SMTP_PASSWORD)
            refused = server.send_message(msg, to_addrs=recipients)
    except smtplib.SMTPAuthenticationError as e:
        raise MailError("The mail server refused the sign-in - check SMTP_USER and SMTP_PASSWORD in .env.") from e
    except smtplib.SMTPRecipientsRefused as e:
        raise MailError(f"The mail server refused the address(es): {', '.join(e.recipients)}") from e
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"Could not send the email ({type(e).__name__}: {e}).") from e
    if refused:
        raise MailError(f"Sent, but the mail server refused: {', '.join(refused)}")
