"""Login and tokens for the OrcaCloud-compatible server.

OrcaSlicer v2.5.3 expects Supabase GoTrue (OrcaCloudServiceAgent.cpp):
- the login WebView (/orcaslicer-login) gets a PKCE challenge from the app, signs the user in,
  and hands back {"code", "state"};
- the app exchanges it at POST /auth/v1/token?grant_type=pkce {auth_code, code_verifier};
- it refreshes at POST /auth/v1/token?grant_type=refresh_token {refresh_token} 15 minutes
  before the JWT's `exp`; refresh tokens rotate on every use;
- the session JSON carries access_token, refresh_token, user.id and
  user.user_metadata.{username, display_name} (set_user_session).

Here users are a fixed list from the server config, passwords are PBKDF2 hashes, access
tokens are HS256 JWTs, and refresh tokens are random strings kept in a small state file so a
restart does not sign everyone out.

Password-reset tokens (#24) live in the same state file, under "reset_tokens": only their
sha256, 30 minutes, one per user, spent on first use.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .cloudstore import new_user_id
from .passwords import PasswordStore

ACCESS_TTL = 3600
CODE_TTL = 300
REFRESH_TTL = 90 * 24 * 3600
# Two Orca instances on one machine can spend the same refresh token at once; within this
# window the second one gets the same successor instead of a rejection.
REUSE_GRACE = 60
PBKDF2_ITERATIONS = 600_000
RESET_TTL = 30 * 60  # a password-reset link lives this long


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iterations, salt, expected = encoded.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), _unb64(salt), int(iterations))
    return hmac.compare_digest(_b64(dk), expected)


_dummy = None
_dummy_lock = threading.Lock()


def dummy_hash() -> str:
    """A hash with the real iteration count, built once per process, for unknown users.

    Verifying against it costs the same as verifying a real user's hash, so login timing
    does not tell which user names exist.
    """
    global _dummy
    if _dummy is None:
        with _dummy_lock:
            if _dummy is None:
                _dummy = hash_password(secrets.token_urlsafe(16))
    return _dummy


@dataclass(frozen=True)
class User:
    username: str
    password_hash: str
    display_name: str = ""
    email: str = ""  # optional, set by the admin in users.json; where a reset link is mailed (#24)

    @property
    def id(self) -> str:
        return new_user_id(self.username)


class AuthError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class Auth:
    def __init__(self, users, secret: bytes, state_file, clock=time.time, passwords_file=None):
        self.users = {u.username: u for u in users}
        self.by_id = {u.id: u for u in users}
        self.secret = secret
        self.state_file = Path(state_file)
        self.clock = clock
        # Changed passwords (#24): next to the state file unless given.
        self.passwords = PasswordStore(passwords_file or self.state_file.with_name("passwords.json"), clock=clock)
        self._lock = threading.Lock()
        self._codes = {}  # code -> {user_id, challenge, expires}
        state = self._load_state()
        self._refresh = state.get("refresh_tokens", {})  # sha256(token) -> {user_id, expires, successor?, rotated_at?}
        self._reset = state.get("reset_tokens", {})  # sha256(token) -> {user_id, issued, expires}

    # -- state file -------------------------------------------------------------------------
    def _load_state(self) -> dict:
        try:
            state = json.loads(self.state_file.read_text())
        except (FileNotFoundError, ValueError):
            return {}
        return {k: v for k, v in state.items() if isinstance(v, dict)} if isinstance(state, dict) else {}

    def _save_state(self):
        now = self.clock()
        self._refresh = {k: v for k, v in self._refresh.items() if v["expires"] > now and not self._revoked(v)}
        self._reset = {k: v for k, v in self._reset.items() if v["expires"] > now and not self._revoked(v)}
        tmp = self.state_file.with_suffix(".tmp")
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"refresh_tokens": self._refresh, "reset_tokens": self._reset}, f)
        os.replace(tmp, self.state_file)

    def _revoked(self, entry) -> bool:
        """A refresh or reset token issued before its user's last password change (#24)."""
        user = self.by_id.get(entry["user_id"])
        set_at = self.passwords.set_at(user.username) if user else None
        # Entries from before #24 have no "issued"; every new one lives exactly REFRESH_TTL.
        issued = entry.get("issued", entry["expires"] - REFRESH_TTL)
        return set_at is not None and issued < set_at

    @staticmethod
    def _key(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    # -- users ------------------------------------------------------------------------------
    def current_hash(self, user: User) -> str:
        """The hash a login is checked against: a live passwords.json entry, else users.json."""
        entry = self.passwords.entry(user)
        return entry["password_hash"] if entry else user.password_hash

    def check_password(self, username: str, password: str):
        user = self.users.get(username)
        # Hash even for an unknown user, so timing does not tell which names exist.
        encoded = self.current_hash(user) if user else dummy_hash()
        ok = verify_password(password or "", encoded)
        return user if (user and ok) else None

    # -- JWT --------------------------------------------------------------------------------
    def _jwt(self, user: User, now: int) -> str:
        header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        claims = {"sub": user.id, "iat": now, "exp": now + ACCESS_TTL, "role": "authenticated",
                  "user_metadata": {"username": user.username}}
        payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
        sig = _b64(hmac.new(self.secret, f"{header}.{payload}".encode(), hashlib.sha256).digest())
        return f"{header}.{payload}.{sig}"

    def verify_access(self, token: str):
        """The User a bearer token belongs to, or None."""
        try:
            header, payload, sig = token.split(".")
        except (AttributeError, ValueError):
            return None
        good = _b64(hmac.new(self.secret, f"{header}.{payload}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(good, sig):
            return None
        try:
            claims = json.loads(_unb64(payload))
        except ValueError:
            return None
        if claims.get("exp", 0) <= self.clock():
            return None
        user = self.by_id.get(claims.get("sub"))
        if user is None:
            return None
        set_at = self.passwords.set_at(user.username)
        if set_at is not None and claims.get("iat", 0) < set_at:
            return None  # issued before the password changed (#24)
        return user

    def _session(self, user: User, refresh_token: str) -> dict:
        now = int(self.clock())
        return {
            "access_token": self._jwt(user, now), "token_type": "bearer", "expires_in": ACCESS_TTL,
            "expires_at": now + ACCESS_TTL, "refresh_token": refresh_token,
            "user": {"id": user.id, "aud": "authenticated", "role": "authenticated",
                     "user_metadata": {"username": user.username,
                                       "display_name": user.display_name or user.username}},
        }

    def _new_refresh(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        self._refresh[self._key(token)] = {"user_id": user.id, "issued": now, "expires": now + REFRESH_TTL}
        return token

    # -- flows ------------------------------------------------------------------------------
    def authorize(self, username, password, challenge, method="S256") -> str:
        if method != "S256" or not challenge:
            raise AuthError("bad_code_challenge", "S256 code_challenge required")
        user = self.check_password(username, password)
        if user is None:
            raise AuthError("invalid_credentials", "Invalid login credentials")
        code = secrets.token_urlsafe(24)
        with self._lock:
            self._codes[code] = {"user_id": user.id, "challenge": challenge, "expires": self.clock() + CODE_TTL}
        return code

    def exchange(self, code, verifier) -> dict:
        with self._lock:
            entry = self._codes.pop(code or "", None)  # one try per code, right or wrong
            if entry is None or entry["expires"] < self.clock():
                raise AuthError("flow_state_not_found", "invalid or expired code")
            challenge = _b64(hashlib.sha256((verifier or "").encode()).digest())
            if not hmac.compare_digest(challenge, entry["challenge"]):
                raise AuthError("bad_code_verifier", "code verifier does not match")
            user = self.by_id[entry["user_id"]]
            session = self._session(user, self._new_refresh(user))
            self._save_state()
            return session

    def refresh(self, token):
        """A new session for a refresh token, or None."""
        with self._lock:
            now = self.clock()
            entry = self._refresh.get(self._key(token or ""))
            if entry is None or entry["expires"] <= now or self._revoked(entry):
                return None
            user = self.by_id.get(entry["user_id"])
            if user is None:
                return None
            if "successor" in entry:
                # Spent already: its expiry was cut to the grace window when it was spent.
                return self._session(user, entry["successor"])
            successor = self._new_refresh(user)
            entry["successor"], entry["rotated_at"] = successor, now
            # The spent token only lives on for the grace window.
            entry["expires"] = min(entry["expires"], now + REUSE_GRACE + 1)
            self._save_state()
            return self._session(user, successor)

    def set_password(self, username: str, password: str, iterations: int = PBKDF2_ITERATIONS):
        """Give a users.json user a new password (in passwords.json) and sign them out everywhere."""
        user = self.users.get(username)
        if user is None:
            raise KeyError(username)
        encoded = hash_password(password, iterations)
        with self._lock:
            self.passwords.set(user, encoded, self.users.values())
            self._reset = {k: v for k, v in self._reset.items() if v["user_id"] != user.id}
        self.logout(user)

    # -- password reset by email (#24) ------------------------------------------------------
    def create_reset_token(self, username):
        """(User, token) for a user with an email address, replacing any earlier token of
        theirs; None for an unknown user or one without email. Only sha256(token) is kept."""
        user = self.users.get(username) if isinstance(username, str) else None
        if user is None or not user.email:
            return None
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._reset = {k: v for k, v in self._reset.items() if v["user_id"] != user.id}
            self._reset[self._key(token)] = {"user_id": user.id, "issued": now, "expires": now + RESET_TTL}
            self._save_state()
        return user, token

    def _live_reset(self, entry):
        if entry is None or entry["expires"] <= self.clock() or self._revoked(entry):
            return None
        return self.by_id.get(entry["user_id"])

    def reset_token_valid(self, token) -> bool:
        """Whether a reset link still works. Spends nothing."""
        if not isinstance(token, str):
            return False
        with self._lock:
            return self._live_reset(self._reset.get(self._key(token))) is not None

    def reset_password(self, token, password: str, iterations: int = PBKDF2_ITERATIONS):
        """Spend a reset token (right or wrong, it is gone) and set the new password. The User,
        or None if the token is unknown, used, expired or older than a later password change."""
        if not isinstance(token, str) or not password:
            return None
        with self._lock:
            entry = self._reset.pop(self._key(token), None)
            if entry is not None:
                self._save_state()
            user = self._live_reset(entry)
        if user is None:
            return None
        self.set_password(user.username, password, iterations)
        return user

    def logout(self, user: User):
        with self._lock:
            self._refresh = {k: v for k, v in self._refresh.items() if v["user_id"] != user.id}
            self._save_state()
