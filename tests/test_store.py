import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from orca_config_cloud.presets import Preset
from orca_config_cloud.store import GitStore, StoreError, StoreRaceError, StoreRemoteMismatch


def P(name, content="v1", ptype="filament", base_id="GFSL99"):
    body = {"name": name, "nozzle_temperature": [content]}
    return Preset(ptype, name, json.dumps(body, indent=4).encode(), {"base_id": base_id})


class GitStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.remote = root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.a = GitStore(root / "a", str(self.remote), device="laptop")
        self.b = GitStore(root / "b", str(self.remote), device="desktop")

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_remote_reads_as_no_presets(self):
        self.assertEqual(self.a.fetch(), {})

    def test_round_trip_between_two_machines(self):
        p = P("Brand ASA - hardened + bimetal (0.4) @My Printer")  # awkward but realistic name
        q = P("0.20mm Standard", ptype="process", base_id="")
        self.a.fetch()
        self.a.commit_and_push({p.key: p, q.key: q}, set(), "sync from laptop")
        got = self.b.fetch()
        self.assertEqual(got, {p.key: p, q.key: q})

    def test_delete_and_history(self):
        p1, p2 = P("A", "v1"), P("A", "v2")
        self.a.fetch()
        self.a.commit_and_push({p1.key: p1}, set(), "add A")
        self.a.fetch()
        self.a.commit_and_push({p2.key: p2}, set(), "edit A")
        self.a.fetch()
        self.a.commit_and_push({}, {p2.key}, "delete A")
        self.assertEqual(self.b.fetch(), {})
        subjects = [h["subject"] for h in self.b.history("filament/A")]
        self.assertEqual(subjects, ["delete A", "edit A", "add A"])
        # every old version can still be read back
        old = self.b.read_version(self.b.history("filament/A")[2]["commit"], "filament/A")
        self.assertEqual(old, p1)

    def test_nothing_to_commit_makes_no_commit(self):
        p = P("A")
        self.a.fetch()
        self.a.commit_and_push({p.key: p}, set(), "add A")
        self.a.fetch()
        self.assertIsNone(self.a.commit_and_push({p.key: p}, set(), "same again"))
        self.assertEqual(len(self.a.history("filament/A")), 1)

    def test_concurrent_push_is_detected_not_overwritten(self):
        self.a.fetch()
        self.b.fetch()
        self.a.commit_and_push({"filament/A": P("A")}, set(), "laptop")
        with self.assertRaises(StoreRaceError):
            self.b.commit_and_push({"filament/B": P("B")}, set(), "desktop")
        # b re-fetches, sees a's work, and can push on top of it
        self.assertIn("filament/A", self.b.fetch())
        self.b.commit_and_push({"filament/B": P("B")}, set(), "desktop")
        self.assertEqual(sorted(self.a.fetch()), ["filament/A", "filament/B"])

    def test_store_keeps_only_portable_info(self):
        p = P("A", base_id="GFSL99")
        self.a.fetch()
        self.a.commit_and_push({p.key: p}, set(), "add A")
        info = subprocess.run(
            ["git", "-C", str(self.a.workdir), "show", "main:presets/filament/A.info"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertEqual(info, "base_id = GFSL99\n")


class RemoteUrlTest(unittest.TestCase):
    """The store URL is recorded on first use; a different --remote later is an error unless
    switch_remote() has checked the new store and recorded it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = self.bare("old.git")
        self.workdir = self.root / "state" / "store.git"
        a = GitStore(self.workdir, str(self.old), device="laptop")
        a.fetch()
        a.commit_and_push({"filament/A": P("A")}, set(), "add A")

    def tearDown(self):
        self.tmp.cleanup()

    def bare(self, name):
        path = self.root / name
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
        return path

    def at(self, url):
        return GitStore(self.workdir, str(url), device="laptop")

    def test_same_url_works_as_before(self):
        self.assertEqual(sorted(self.at(self.old).fetch()), ["filament/A"])

    def test_different_url_is_refused_naming_the_stored_one(self):
        new = self.bare("new.git")
        for op in (lambda s: s.fetch(), lambda s: s.commit_and_push({}, set(), "x"),
                   lambda s: s.history("filament/A")):
            with self.assertRaises(StoreRemoteMismatch) as cm:
                op(self.at(new))
            msg = str(cm.exception)
            self.assertIn(str(self.old), msg)
            self.assertIn(str(new), msg)
            self.assertIn("--switch-remote", msg)
        self.assertEqual(self.at(self.old).stored_url(), str(self.old))
        self.assertEqual(GitStore(self.root / "new-state", str(new), "x").fetch(), {})  # nothing pushed there

    def test_switch_to_an_empty_store(self):
        new = self.bare("new.git")
        store = self.at(new)
        self.assertFalse(store.switch_remote())  # False: base.json no longer describes this store
        self.assertEqual(store.stored_url(), str(new))
        self.assertEqual(store.fetch(), {})

    def test_switch_to_a_store_with_related_history(self):
        # the same store moved to another server, and someone synced to it since
        moved = self.root / "moved.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.old), str(moved)], check=True)
        other = GitStore(self.root / "desktop", str(moved), device="desktop")
        other.fetch()
        other.commit_and_push({"filament/B": P("B")}, set(), "add B")
        store = self.at(moved)
        self.assertTrue(store.switch_remote())  # True: it contains what base.json was made from
        self.assertEqual(sorted(store.fetch()), ["filament/A", "filament/B"])

    def test_switch_to_an_older_copy_of_the_store(self):
        older = self.root / "older.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.old), str(older)], check=True)
        a = self.at(self.old)
        a.fetch()
        a.commit_and_push({"filament/B": P("B")}, set(), "add B")  # the old store moves on
        store = self.at(older)
        self.assertFalse(store.switch_remote())  # related, but behind: base.json is ahead of it
        self.assertEqual(sorted(store.fetch()), ["filament/A"])

    def test_switch_to_an_unrelated_store_is_refused(self):
        unrelated = self.bare("unrelated.git")
        s = GitStore(self.root / "u", str(unrelated), device="x")
        s.fetch()
        s.commit_and_push({"filament/Z": P("Z")}, set(), "add Z")
        with self.assertRaises(StoreError) as cm:
            self.at(unrelated).switch_remote()
        self.assertIn("no history in common", str(cm.exception))
        self.assertEqual(self.at(self.old).stored_url(), str(self.old))
        self.assertEqual(sorted(self.at(self.old).fetch()), ["filament/A"])

    def test_switch_to_an_unreachable_store_is_refused(self):
        with self.assertRaises(StoreError):
            self.at(self.root / "missing.git").switch_remote()
        self.assertEqual(self.at(self.old).stored_url(), str(self.old))

    def test_switch_before_any_sync_just_records_the_url(self):
        new = self.bare("new.git")
        store = GitStore(self.root / "fresh-state", str(new), device="laptop")
        store.switch_remote()
        self.assertEqual(store.stored_url(), str(new))


if __name__ == "__main__":
    unittest.main()
