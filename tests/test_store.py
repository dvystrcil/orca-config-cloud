import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from orca_config_cloud.presets import Preset
from orca_config_cloud.store import GitStore, StoreRaceError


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


if __name__ == "__main__":
    unittest.main()
