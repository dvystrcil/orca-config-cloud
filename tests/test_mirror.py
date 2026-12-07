"""AC1 (#9): every store commit is pushed to a mirror remote (the NAS bare repo), in the
background. A failed push is logged and retried on the next write; it never blocks or fails
a sync. An empty store is seeded once from the mirror, so server commits fast-forward it.

The mirrors here are local bare repositories: no network."""

import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from orca_config_cloud.cloudstore import ProfileStore
from orca_config_cloud.mirror import Mirror
from tests.server_helpers import FakeClock


def git(repo, *args):
    return subprocess.run(["git", "--git-dir", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def rev(repo, ref="refs/heads/main"):
    r = subprocess.run(["git", "--git-dir", str(repo), "rev-parse", "--verify", "-q", ref],
                       capture_output=True, text=True)
    return r.stdout.strip() or None


def bare(path):
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True, capture_output=True)
    return path


def content(name="My PLA"):
    return {"name": name, "type": "filament", "inherits": "Generic PLA @System", "version": "2.5.0.3"}


class MirrorCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store_dir = self.tmp / "store.git"
        self.mirrors = []

    def tearDown(self):
        for m in self.mirrors:
            m.stop()
        self._tmp.cleanup()

    def open(self, url, seed=True):
        """Open the store as `serve` does. seed=False skips seeding, as for a store that
        already has history (seeding an empty store needs a readable mirror)."""
        mirror = Mirror(self.store_dir, str(url))
        self.mirrors.append(mirror)
        if seed:
            mirror.seed()
        store = ProfileStore(self.store_dir, clock=FakeClock(), on_commit=mirror.notify)
        mirror.start()
        return store, mirror

    def push(self, store, name="My PLA"):
        st, body = store.push(str(uuid.uuid4()), name, content(name))
        self.assertEqual(st, 200, body)
        return body


class PushTest(MirrorCase):
    def test_each_commit_reaches_the_mirror(self):
        remote = bare(self.tmp / "nas.git")
        store, mirror = self.open(remote)
        self.push(store)
        self.assertTrue(mirror.flush(10))
        self.assertEqual(rev(remote), store.head())
        self.push(store, "Other PLA")
        self.assertTrue(mirror.flush(10))
        self.assertEqual(rev(remote), store.head())

    def test_unreachable_mirror_does_not_fail_the_sync_and_is_retried_on_the_next_write(self):
        missing = self.tmp / "nas-down.git"  # does not exist yet: every push fails
        store, mirror = self.open(missing, seed=False)
        with self.assertLogs("orca_config_cloud.mirror", "WARNING") as logs:
            first = self.push(store)
            self.assertTrue(mirror.flush(10))
        self.assertIn("retrying on the next write", "\n".join(logs.output))
        self.assertIsNotNone(mirror.last_error)

        bare(missing)  # the NAS is back
        self.push(store, "Other PLA")
        self.assertTrue(mirror.flush(10))
        self.assertEqual(rev(missing), store.head())
        self.assertIn(first["id"], git(missing, "show", "main~1:profiles/filament/My PLA.json"))
        self.assertIsNone(mirror.last_error)

    def test_startup_pushes_what_an_earlier_run_could_not(self):
        missing = self.tmp / "nas-down.git"
        store, mirror = self.open(missing, seed=False)
        with self.assertLogs("orca_config_cloud.mirror", "WARNING"):
            self.push(store)
            mirror.flush(10)
        mirror.stop()
        bare(missing)
        store, mirror = self.open(missing)  # a restart, with no new write
        self.assertTrue(mirror.flush(10))
        self.assertEqual(rev(missing), store.head())

    def test_a_diverged_mirror_is_logged_loudly_and_never_force_pushed(self):
        remote = bare(self.tmp / "nas.git")
        store, mirror = self.open(remote)
        self.push(store)
        mirror.flush(10)
        # Someone commits to the mirror directly.
        tree = git(remote, "rev-parse", "main^{tree}")
        theirs = subprocess.run(["git", "--git-dir", str(remote), "commit-tree", tree, "-p", "main", "-m", "x"],
                                capture_output=True, text=True, check=True,
                                env={"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b", "GIT_COMMITTER_NAME": "a",
                                     "GIT_COMMITTER_EMAIL": "a@b", "PATH": "/usr/bin:/bin"}).stdout.strip()
        git(remote, "update-ref", "refs/heads/main", theirs)
        with self.assertLogs("orca_config_cloud.mirror", "ERROR") as logs:
            self.push(store, "Other PLA")
            mirror.flush(10)
        self.assertIn("MIRROR DIVERGED", "\n".join(logs.output))
        self.assertEqual(rev(remote), theirs)


class SeedTest(MirrorCase):
    def nas_with_history(self):
        """A NAS repo as the old sync tool left it: presets/ files, no profiles/."""
        remote = bare(self.tmp / "nas.git")
        work = self.tmp / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
        (work / "presets/filament").mkdir(parents=True)
        (work / "presets/filament/Old PLA.json").write_text('{\n\t"name": "Old PLA"\n}\n')
        (work / "presets/filament/Old PLA.info").write_text("base_id = GFL99\n")
        env = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "-C", str(work), *env, "add", "presets"], check=True)
        subprocess.run(["git", "-C", str(work), *env, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "sync"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "-q", str(remote), "main"], check=True,
                       capture_output=True)
        return remote

    def test_an_empty_store_is_seeded_and_server_commits_fast_forward_the_mirror(self):
        remote = self.nas_with_history()
        old = rev(remote)
        store, mirror = self.open(remote)
        self.assertEqual(store.head(), old)
        self.push(store)
        self.assertTrue(mirror.flush(10))
        self.assertEqual(rev(remote), store.head())
        self.assertEqual(git(remote, "rev-parse", "main~1"), old)
        files = git(remote, "ls-tree", "-r", "--name-only", "main")
        self.assertIn("presets/filament/Old PLA.json", files)
        self.assertIn("profiles/filament/My PLA.json", files)

    def test_a_store_with_history_is_not_seeded_again(self):
        remote = self.nas_with_history()
        store, mirror = self.open(bare(self.tmp / "other.git"))
        self.push(store)
        mirror.stop()
        mine = store.head()
        self.assertFalse(Mirror(self.store_dir, str(remote)).seed())
        self.assertEqual(rev(self.store_dir), mine)

    def test_an_empty_mirror_starts_an_empty_store(self):
        store, _ = self.open(bare(self.tmp / "nas.git"))
        self.assertIsNone(store.head())

    def test_an_unreadable_mirror_with_an_empty_store_refuses_to_start(self):
        from orca_config_cloud.mirror import MirrorError

        with self.assertRaises(MirrorError):
            Mirror(self.store_dir, str(self.tmp / "nope.git")).seed()


class ServerTest(unittest.TestCase):
    def test_sync_returns_200_while_the_mirror_is_unreachable(self):
        import threading

        from orca_config_cloud.auth import Auth, User, hash_password
        from orca_config_cloud.server import make_server
        from tests.server_helpers import PASSWORD, USERNAME, ServerCase

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            mirror = Mirror(tmp / "store.git", str(tmp / "nas-down.git"))
            store = ProfileStore(tmp / "store.git", clock=FakeClock(), on_commit=mirror.notify)
            mirror.start()
            user = User(USERNAME, hash_password(PASSWORD, iterations=1000), "Owner")
            auth = Auth([user], secret=b"x" * 32, state_file=tmp / "auth.json", clock=FakeClock())
            httpd = make_server(("127.0.0.1", 0), store, auth)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            case = ServerCase()
            case.base = f"http://127.0.0.1:{httpd.server_address[1]}"
            try:
                case.session = case.login_session()
                with self.assertLogs("orca_config_cloud.mirror", "WARNING"):
                    st, body = case.request("POST", "/api/v1/sync/push",
                                            {"id": str(uuid.uuid4()), "name": "My PLA", "content": content()},
                                            case.bearer())
                    mirror.flush(10)
                self.assertEqual(st, 200, body)
                self.assertEqual(body["updated_time"], store.cursor())
            finally:
                mirror.stop()
                httpd.shutdown()
                httpd.server_close()


class CliTest(MirrorCase):
    def test_serve_flags_wire_the_mirror_and_seed_before_loading(self):
        from orca_config_cloud import cli

        remote = SeedTest.nas_with_history(self)
        args = cli._parser().parse_args(["serve", "--store", str(self.store_dir), "--users", "u.json",
                                         "--mirror", str(remote), "--mirror-ssh-key", "/k/id_ed25519",
                                         "--mirror-known-hosts", "/k/known_hosts"])
        store, mirror = cli.open_store(args)
        self.mirrors.append(mirror)
        self.assertEqual(store.head(), rev(remote))
        self.assertIn("-i /k/id_ed25519", mirror._env["GIT_SSH_COMMAND"])
        self.assertIn("UserKnownHostsFile=/k/known_hosts", mirror._env["GIT_SSH_COMMAND"])
        self.push(store)
        self.assertTrue(mirror.flush(10))
        self.assertEqual(rev(remote), store.head())

    def test_without_mirror_there_is_no_mirror(self):
        from orca_config_cloud import cli

        args = cli._parser().parse_args(["serve", "--store", str(self.store_dir), "--users", "u.json"])
        store, mirror = cli.open_store(args)
        self.assertIsNone(mirror)
        self.assertIsNone(store.on_commit)
