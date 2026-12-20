"""#24 slice 1: the writable password store (<state-dir>/passwords.json) next to the read-only
users.json, and what a password change does to existing sessions."""

import json
import tempfile
import unittest
from pathlib import Path

from orca_config_cloud.auth import Auth, User, hash_password
from tests.server_helpers import FakeClock

OLD = "old password"
NEW = "new password"


def user(name="alice", password=OLD, **kw):
    return User(name, hash_password(password, iterations=1000), **kw)


class PasswordStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clock = FakeClock()

    def tearDown(self):
        self._tmp.cleanup()

    def auth(self, users):
        return Auth(users, b"k" * 32, self.tmp / "auth-state.json", clock=self.clock)

    def test_override_wins_over_users_json(self):
        a = self.auth([user()])
        a.set_password("alice", NEW, iterations=1000)
        self.assertIsNone(a.check_password("alice", OLD))
        self.assertEqual(a.check_password("alice", NEW).username, "alice")
        # and a fresh process reads it back from <state-dir>/passwords.json
        b = self.auth([a.users["alice"]])
        self.assertIsNone(b.check_password("alice", OLD))
        self.assertIsNotNone(b.check_password("alice", NEW))


    def test_stale_override_loses_after_a_users_json_edit(self):
        a = self.auth([user()])
        a.set_password("alice", NEW, iterations=1000)
        # The admin forces a reset by putting a new hash in users.json; the server restarts.
        b = self.auth([user(password="admin set")])
        self.assertIsNone(b.check_password("alice", NEW), "the override's base no longer matches")
        self.assertIsNotNone(b.check_password("alice", "admin set"))

    def test_stale_and_unknown_entries_are_dropped_on_the_next_write(self):
        a = self.auth([user(), user("bob")])
        a.set_password("alice", NEW, iterations=1000)
        a.set_password("bob", NEW, iterations=1000)
        b = self.auth([user(password="admin set"), user("carol")])  # alice edited, bob removed
        b.set_password("carol", NEW, iterations=1000)
        data = json.loads((self.tmp / "passwords.json").read_text())
        self.assertEqual(data["version"], 1)
        self.assertEqual(sorted(data["users"]), ["carol"])
        self.assertEqual(sorted(data["users"]["carol"]), ["base", "password_hash", "set_at"])
        self.assertEqual(data["users"]["carol"]["set_at"], self.clock.now)

    def test_an_unknown_user_gets_no_entry(self):
        a = self.auth([user()])
        with self.assertRaises(KeyError):
            a.set_password("mallory", NEW, iterations=1000)
        self.assertFalse((self.tmp / "passwords.json").exists())

    def test_a_running_server_sees_a_change_made_by_another_process(self):
        server = self.auth([user()])
        self.assertIsNotNone(server.check_password("alice", OLD))
        admin = self.auth([server.users["alice"]])  # e.g. `set-password` via kubectl exec
        admin.set_password("alice", NEW, iterations=1000)
        self.assertIsNone(server.check_password("alice", OLD))
        self.assertIsNotNone(server.check_password("alice", NEW))

    def test_file_is_private(self):
        import stat
        a = self.auth([user()])
        a.set_password("alice", NEW, iterations=1000)
        mode = stat.S_IMODE((self.tmp / "passwords.json").stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.assertFalse((self.tmp / "passwords.tmp").exists())

    def test_a_broken_file_is_ignored(self):
        (self.tmp / "passwords.json").write_text("{not json")
        a = self.auth([user()])
        self.assertIsNotNone(a.check_password("alice", OLD))


if __name__ == "__main__":
    unittest.main()
