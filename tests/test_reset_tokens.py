"""#24 slice 3: password-reset tokens in Auth (auth-state.json "reset_tokens")."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from orca_config_cloud.auth import RESET_TTL, Auth, User, hash_password
from orca_config_cloud.passwords import PasswordStore
from tests.server_helpers import FakeClock

OLD, NEW = "old password", "new password"


def user(name="alice", email="alice@example.com"):
    return User(name, hash_password(OLD, iterations=1000), email=email)


class ResetTokenTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clock = FakeClock()
        self.users = [user(), user("bob", email=""), user("carol", email="carol@example.org")]
        self.auth = self.make()

    def tearDown(self):
        self._tmp.cleanup()

    def make(self):
        return Auth(self.users, b"k" * 32, self.tmp / "auth-state.json", clock=self.clock)

    def reset(self, token, password=NEW, auth=None):
        return (auth or self.auth).reset_password(token, password, iterations=1000)

    def test_reset_token_sets_the_password_and_signs_out(self):
        u = self.auth.users["alice"]
        session = self.auth._session(u, self.auth._new_refresh(u))
        self.clock.now += 5
        got = self.auth.create_reset_token("alice")
        self.assertIsNotNone(got)
        who, token = got
        self.assertEqual(who.email, "alice@example.com")
        self.clock.now += 5
        self.assertEqual(self.reset(token).username, "alice")
        self.assertIsNotNone(self.auth.check_password("alice", NEW))
        self.assertIsNone(self.auth.refresh(session["refresh_token"]))
        self.assertIsNone(self.auth.verify_access(session["access_token"]))

    def test_reset_token_only_its_hash_is_stored(self):
        _, token = self.auth.create_reset_token("alice")
        text = (self.tmp / "auth-state.json").read_text()
        self.assertNotIn(token, text)
        self.assertIn(hashlib.sha256(token.encode()).hexdigest(), json.loads(text)["reset_tokens"])

    def test_reset_token_survives_a_restart(self):
        _, token = self.auth.create_reset_token("alice")
        self.assertIsNotNone(self.reset(token, auth=self.make()))

    def test_reset_token_expires_after_30_minutes(self):
        self.assertEqual(RESET_TTL, 30 * 60)
        _, token = self.auth.create_reset_token("alice")
        self.clock.now += RESET_TTL
        self.assertIsNone(self.reset(token))
        self.assertIsNone(self.auth.check_password("alice", NEW))

    def test_reset_token_is_single_use(self):
        _, token = self.auth.create_reset_token("alice")
        self.assertIsNotNone(self.reset(token))
        self.assertIsNone(self.reset(token, password="third password"))
        self.assertIsNotNone(self.auth.check_password("alice", NEW))

    def test_reset_token_is_spent_even_when_the_password_is_refused(self):
        _, token = self.auth.create_reset_token("alice")
        self.assertIsNone(self.reset(token, password=""))
        self.assertIsNone(self.reset(token))
        self.assertIsNotNone(self.auth.check_password("alice", OLD))

    def test_reset_token_check_does_not_consume_it(self):
        _, token = self.auth.create_reset_token("alice")
        self.assertTrue(self.auth.reset_token_valid(token))
        self.assertFalse(self.auth.reset_token_valid("nope"))
        self.assertIsNotNone(self.reset(token))
        self.assertFalse(self.auth.reset_token_valid(token))

    def test_reset_token_a_new_request_replaces_the_old_one(self):
        _, first = self.auth.create_reset_token("alice")
        _, second = self.auth.create_reset_token("alice")
        self.assertIsNone(self.reset(first))
        self.assertIsNotNone(self.reset(second))

    def test_reset_token_none_for_unknown_user_or_no_email(self):
        self.assertIsNone(self.auth.create_reset_token("mallory"))
        self.assertIsNone(self.auth.create_reset_token("bob"))
        self.assertIsNone(self.auth.create_reset_token(None))

    def test_reset_unknown_token_is_refused(self):
        self.assertIsNone(self.reset("not-a-token"))
        self.assertIsNone(self.reset(None))

    def test_reset_tokens_are_deleted_by_any_password_change(self):
        _, token = self.auth.create_reset_token("alice")
        _, other = self.auth.create_reset_token("carol")
        self.clock.now += 5
        self.auth.set_password("alice", "admin set", iterations=1000)
        self.assertIsNone(self.reset(token))
        self.assertNotIn(hashlib.sha256(token.encode()).hexdigest(),
                         (self.tmp / "auth-state.json").read_text())
        self.assertIsNotNone(self.reset(other), "other users keep their reset tokens")

    def test_reset_token_refused_after_set_password_from_another_process(self):
        _, token = self.auth.create_reset_token("alice")
        self.clock.now += 5
        # `set-password` via kubectl exec writes passwords.json only, never auth-state.json
        PasswordStore(self.tmp / "passwords.json", clock=self.clock).set(
            self.auth.users["alice"], hash_password("admin set", iterations=1000), self.users)
        self.assertIsNone(self.reset(token))
        self.assertIsNotNone(self.auth.check_password("alice", "admin set"))

    def test_reset_tokens_do_not_disturb_refresh_tokens(self):
        u = self.auth.users["carol"]
        session = self.auth._session(u, self.auth._new_refresh(u))
        self.auth._save_state()
        self.auth.create_reset_token("alice")
        self.assertIsNotNone(self.make().refresh(session["refresh_token"]))


if __name__ == "__main__":
    unittest.main()
