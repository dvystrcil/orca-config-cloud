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

    def test_set_holds_a_cross_process_lock_while_it_writes(self):
        # Two writers: the server (a reset) and `set-password` in another process.
        import fcntl
        import threading
        a = self.auth([user()])
        lock = open(self.tmp / "passwords.json.lock", "a+")  # another open file = another process for flock
        fcntl.flock(lock, fcntl.LOCK_EX)
        done = threading.Event()
        t = threading.Thread(target=lambda: (a.set_password("alice", NEW, iterations=1000), done.set()))
        t.start()
        self.assertFalse(done.wait(0.5), "set() wrote while another process held the lock")
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
        self.assertTrue(done.wait(5))
        t.join()
        self.assertIsNotNone(a.check_password("alice", NEW))

    def test_set_rereads_inside_the_lock_so_no_write_is_lost(self):
        users = [user(), user("bob")]
        a, b = self.auth(users), self.auth(users)
        a.check_password("alice", OLD)  # a has read the (empty) file
        b.set_password("bob", NEW, iterations=1000)
        a.set_password("alice", NEW, iterations=1000)
        data = json.loads((self.tmp / "passwords.json").read_text())
        self.assertEqual(sorted(data["users"]), ["alice", "bob"])

    def test_a_broken_file_is_ignored(self):
        (self.tmp / "passwords.json").write_text("{not json")
        a = self.auth([user()])
        self.assertIsNotNone(a.check_password("alice", OLD))



class PasswordChangeSignsOutTest(unittest.TestCase):
    """Design section 4: a change removes the user's refresh tokens and refuses access tokens
    issued before set_at, whether the change was made in this process or another one."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clock = FakeClock()
        self.alice, self.bob = user(), user("bob")
        self.server = self.auth()

    def tearDown(self):
        self._tmp.cleanup()

    def auth(self):
        return Auth([self.alice, self.bob], b"k" * 32, self.tmp / "auth-state.json", clock=self.clock)

    def session(self, a, who):
        u = a.users[who]
        return a._session(u, a._new_refresh(u))

    def test_change_in_this_process_drops_refresh_tokens_and_old_access_tokens(self):
        old, other = self.session(self.server, "alice"), self.session(self.server, "bob")
        self.clock.now += 10
        self.server.set_password("alice", NEW, iterations=1000)
        self.assertIsNone(self.server.refresh(old["refresh_token"]))
        self.assertIsNone(self.server.verify_access(old["access_token"]))
        self.assertIsNotNone(self.server.refresh(other["refresh_token"]), "other users keep their sessions")
        self.assertNotIn(self.alice.id, json.dumps(json.loads((self.tmp / "auth-state.json").read_text())))
        fresh = self.session(self.server, "alice")
        self.assertEqual(self.server.verify_access(fresh["access_token"]).username, "alice")
        self.assertIsNotNone(self.server.refresh(fresh["refresh_token"]))

    def test_change_from_another_process_signs_the_user_out_of_the_running_server(self):
        old = self.session(self.server, "alice")
        self.server._save_state()
        self.clock.now += 10
        self.auth().set_password("alice", NEW, iterations=1000)  # set-password via kubectl exec
        self.assertIsNone(self.server.verify_access(old["access_token"]))
        self.assertIsNone(self.server.refresh(old["refresh_token"]))
        self.server.logout(self.bob)  # any later write of auth-state.json drops alice's old tokens
        self.assertNotIn(self.alice.id, (self.tmp / "auth-state.json").read_text())

    def test_change_while_the_server_is_down_holds_after_a_restart(self):
        old = self.session(self.server, "alice")
        self.server._save_state()
        self.clock.now += 10
        self.auth().set_password("alice", NEW, iterations=1000)
        restarted = self.auth()
        self.assertIsNone(restarted.verify_access(old["access_token"]))
        self.assertIsNone(restarted.refresh(old["refresh_token"]))

    def test_tokens_from_before_this_release_are_judged_by_their_expiry(self):
        # auth-state.json written by an older release has no "issued" field.
        old = self.session(self.server, "alice")
        self.server._save_state()
        state = json.loads((self.tmp / "auth-state.json").read_text())
        for entry in state["refresh_tokens"].values():
            entry.pop("issued", None)
        (self.tmp / "auth-state.json").write_text(json.dumps(state))
        self.assertIsNotNone(self.auth().refresh(old["refresh_token"]), "no change yet: still valid")
        self.clock.now += 10
        self.auth().set_password("alice", NEW, iterations=1000)
        self.assertIsNone(self.auth().refresh(old["refresh_token"]))


if __name__ == "__main__":
    unittest.main()
