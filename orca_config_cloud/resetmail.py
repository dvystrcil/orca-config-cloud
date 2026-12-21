"""Password reset by email (#24): the background worker that makes the token and sends the mail.

A "Forgot password?" request only queues the username. The worker thread looks the user up,
makes a reset token (auth.py) and mails PUBLIC_URL/reset?token=..., so the response is the
same, and takes the same time, for a known user, an unknown one and one without email.
The link is built from the configured public URL, never from the request's Host header.
"""

from __future__ import annotations

import logging
import queue
import threading
from urllib.parse import urlencode

log = logging.getLogger("orca_config_cloud.resetmail")

QUEUE_MAX = 1000  # requests waiting for the worker; more are dropped (and logged)

SUBJECT = "Reset your orca-config-cloud password"
BODY = """Someone asked to reset the password of the orca-config-cloud account "{username}".

To choose a new password, open this link within {minutes} minutes. It works once:

{link}

If you did not ask for this, ignore this mail; your password stays as it is.
"""


class ResetMailer:
    """sender: anything with send(to, subject, text), e.g. SmtpSender; tests use a fake."""

    def __init__(self, auth, sender, public_url: str, ttl_minutes: int):
        self.auth, self.sender, self.ttl_minutes = auth, sender, ttl_minutes
        self.public_url = public_url.rstrip("/")
        self._q: queue.Queue = queue.Queue(QUEUE_MAX)
        self._thread = threading.Thread(target=self._run, name="reset-mail", daemon=True)
        self._thread.start()

    def request(self, username: str) -> None:
        """Queue a reset for this name. Returns at once, whoever it is."""
        try:
            self._q.put_nowait(username)
        except queue.Full:
            log.warning("password reset mail queue full; request dropped")

    def join(self) -> None:
        """Wait until every queued request is handled (for tests)."""
        self._q.join()

    def link(self, token: str) -> str:
        return f"{self.public_url}/reset?{urlencode({'token': token})}"

    def _run(self):
        while True:
            username = self._q.get()
            try:
                self._handle(username)
            except Exception as e:  # noqa: BLE001 - the type only: messages can hold the address
                log.warning("password reset mail not sent: %s", type(e).__name__)
            finally:
                self._q.task_done()

    def _handle(self, username):
        got = self.auth.create_reset_token(username)
        if got is None:
            return  # unknown user or no email: nothing to send, nothing to say
        user, token = got
        self.sender.send(user.email, SUBJECT, BODY.format(username=user.username, minutes=self.ttl_minutes,
                                                          link=self.link(token)))
        log.info("password reset mail sent")
