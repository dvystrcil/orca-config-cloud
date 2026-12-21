"""Shared fixtures for the server tests: a real server on 127.0.0.1, a temporary store."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

from orca_config_cloud.auth import Auth, User, hash_password
from orca_config_cloud.cloudstore import ProfileStore
from orca_config_cloud.server import make_server

USERNAME = "owner"
PASSWORD = "correct horse battery staple"
EMAIL = "owner@example.com"
PUBLIC_URL = "https://orca.example.com"


class FakeSender:
    """Stands in for the SMTP sender: keeps every mail instead of sending it."""

    def __init__(self):
        self.sent = []  # (to, subject, text)
        self.fail = None  # an exception to raise instead

    def send(self, to, subject, text):
        if self.fail:
            raise self.fail
        self.sent.append((to, subject, text))


class FakeClock:
    def __init__(self, start=1_800_000_000):
        self.now = start

    def __call__(self):
        return self.now


def pkce_pair():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class ServerCase:
    """Mixin: setUp starts a server, tearDown stops it. Use with unittest.TestCase."""

    profiles_dir = None  # a system profiles dir for the overrides view, or None
    reset_by_email = False  # True: serve with a FakeSender (self.mail) and PUBLIC_URL

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.clock = FakeClock()
        self.store = ProfileStore(tmp / "store.git", clock=self.clock)
        user = User(username=USERNAME, password_hash=hash_password(PASSWORD, iterations=1000),
                    display_name="The Owner", email=EMAIL)
        nomail = User(username="nomail", password_hash=hash_password(PASSWORD, iterations=1000))
        self.auth = Auth([user, nomail], secret=b"x" * 32, state_file=tmp / "auth-state.json", clock=self.clock)
        self.mail = FakeSender() if self.reset_by_email else None
        self.themes_dir = tmp / "state" / "themes"  # imported web UI themes: the state dir, not the store
        self.httpd = make_server(("127.0.0.1", 0), self.store, self.auth, profiles_dir=self.profiles_dir,
                                 themes_dir=self.themes_dir, mail_sender=self.mail,
                                 public_url=PUBLIC_URL if self.mail else None)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    # -- HTTP -------------------------------------------------------------------------------
    def request(self, method, path, body=None, headers=None, raw=False):
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            if isinstance(body, (bytes, str)):
                data = body.encode() if isinstance(body, str) else body
            else:
                data = json.dumps(body).encode()
                hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req) as r:
                status, text = r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                status, text = e.code, e.read().decode()
        if raw:
            return status, text
        return status, (json.loads(text) if text else None)

    def login_session(self):
        """Log in the way the /orcaslicer-login page does, and exchange the code like Orca."""
        verifier, challenge = pkce_pair()
        st, body = self.request("POST", "/auth/v1/authorize", {
            "username": USERNAME, "password": PASSWORD,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        assert st == 200, (st, body)
        st, session = self.request("POST", "/auth/v1/token?grant_type=pkce",
                                   {"auth_code": body["code"], "code_verifier": verifier})
        assert st == 200, (st, session)
        return session

    def bearer(self, session=None):
        session = session or self.session
        return {"Authorization": f"Bearer {session['access_token']}", "apikey": "anything"}

    def basic(self, user=USERNAME, password=PASSWORD):
        tok = base64.b64encode(f"{user}:{password}".encode()).decode()
        return {"Authorization": f"Basic {tok}"}
