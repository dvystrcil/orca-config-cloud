"""Sending mail with the standard library (#24): password-reset links to an SMTP relay.

Port 465 is implicit TLS; any other port must offer STARTTLS. The certificate is checked with
the system's CA store. The password comes from a file (a mounted secret), read once at start.
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

TIMEOUT = 30  # seconds per SMTP connection


class SmtpSender:
    def __init__(self, host: str, port: int, user: str | None, password: str | None, mail_from: str):
        self.host, self.port, self.user, self.password, self.mail_from = host, port, user, password, mail_from

    def send(self, to: str, subject: str, text: str) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.mail_from, to, subject
        msg.set_content(text)
        context = ssl.create_default_context()
        if self.port == 465:
            conn = smtplib.SMTP_SSL(self.host, self.port, timeout=TIMEOUT, context=context)
        else:
            conn = smtplib.SMTP(self.host, self.port, timeout=TIMEOUT)
        with conn as smtp:
            if self.port != 465:
                smtp.starttls(context=context)
            if self.user:
                smtp.login(self.user, self.password or "")
            smtp.send_message(msg)
