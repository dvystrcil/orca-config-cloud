"""Changed passwords: <state-dir>/passwords.json, next to the read-only users.json (#24).

users.json is a mounted secret the server cannot write, so a password set later (by the admin's
`set-password`, or by a reset) lives here:

    {"version": 1, "users": {"<username>": {"password_hash": "pbkdf2_sha256$...",
                                            "set_at": <epoch seconds>,
                                            "base": "<sha256 of the users.json hash it replaced>"}}}

An entry counts only while `base` still matches the user's current users.json hash. If the
admin puts a new hash in users.json, the entry goes stale and users.json wins again, so editing
users.json stays the admin's forced reset. Stale entries, and entries for names no longer in
users.json, are dropped on the next write. The file never adds a user.

Readers re-read the file when it changes on disk, so a `set-password` run in another process
(kubectl exec, docker compose exec) takes effect without a restart.

Two processes write it (the server, for a reset by email, and `set-password`), so a write holds
an flock on `passwords.json.lock` and re-reads the file inside it: neither drops the other's entry.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import threading
import time
from pathlib import Path

VERSION = 1


def base_of(users_json_hash: str) -> str:
    """What an entry's `base` must equal: the sha256 of the users.json hash it overrides."""
    return hashlib.sha256(users_json_hash.encode()).hexdigest()


class PasswordStore:
    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.Lock()
        self._seen = None  # (st_ino, st_mtime_ns, st_size) of the file last read; None = never
        self._users = {}

    def _signature(self):
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return "missing"
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _current(self) -> dict:
        """All entries on disk, re-read if the file changed since the last read."""
        with self._lock:
            sig = self._signature()
            if sig != self._seen:
                self._users = self._read() if sig != "missing" else {}
                self._seen = sig
            return self._users

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (FileNotFoundError, ValueError):
            return {}
        users = data.get("users") if isinstance(data, dict) else None
        if not isinstance(users, dict):
            return {}
        return {name: e for name, e in users.items()
                if isinstance(e, dict) and {"password_hash", "set_at", "base"} <= e.keys()}

    def entry(self, user):
        """The live entry for this User (from users.json), or None if it has none or it is stale."""
        e = self._current().get(user.username)
        if e is None or e["base"] != base_of(user.password_hash):
            return None
        return e

    def set_at(self, username: str):
        """When this user's password last changed here (epoch seconds), or None. Stale entries
        count too, until the next write drops them: refusing a pre-change token is the safe side."""
        e = self._current().get(username)
        return e["set_at"] if e else None

    def set(self, user, password_hash: str, users) -> dict:
        """Record a new password for `user`. `users` is every User in users.json: entries for
        anyone else who is gone, or whose entry is stale, are dropped. Returns the entry."""
        known = {u.username: u for u in users}
        if known.get(user.username) != user:
            raise KeyError(user.username)
        with self._file_lock():
            with self._lock:
                self._seen = None  # read what is on disk now, under the lock
            keep = {name: e for name, e in self._current().items()
                    if name in known and e["base"] == base_of(known[name].password_hash)}
            entry = {"password_hash": password_hash, "set_at": int(self.clock()),
                     "base": base_of(user.password_hash)}
            keep[user.username] = entry
            self._write(keep)
        return entry

    @contextlib.contextmanager
    def _file_lock(self):
        """An exclusive flock on <file>.lock, shared with writers in other processes."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing drops the lock

    def _write(self, users: dict):
        # The same way Auth._save_state writes: a private temp file, then an atomic rename.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)  # a leftover temp file keeps its old mode otherwise
        with os.fdopen(fd, "w") as f:
            json.dump({"version": VERSION, "users": users}, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)
