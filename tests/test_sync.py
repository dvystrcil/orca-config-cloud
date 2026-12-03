"""End to end: two machines with their own Orca user folders sync through one git store."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from orca_config_cloud.presets import scan_user_dir
from orca_config_cloud.sync import Machine, sync


def write(user_dir, name, temp, ptype="filament"):
    d = Path(user_dir) / ptype
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"name": name, "nozzle_temperature": [temp]}, indent=4))
    (d / f"{name}.info").write_text("sync_info = \nuser_id = \nsetting_id = \nbase_id = GFSL99\nupdated_time = 1\n")


def temps(user_dir):
    return {k: json.loads(p.json_bytes)["nozzle_temperature"][0] for k, p in scan_user_dir(user_dir).items()}


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.remote = self.root / "store.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.orca_running = {"laptop": False, "desktop": False}
        self.laptop = self.machine("laptop")
        self.desktop = self.machine("desktop")

    def tearDown(self):
        self.tmp.cleanup()

    def machine(self, name):
        data_dir = self.root / name / "OrcaSlicer"
        (data_dir / "user" / "default").mkdir(parents=True)
        return Machine(
            data_dir=data_dir,
            user_folder="default",
            state_dir=self.root / name / "state",
            remote_url=str(self.remote),
            device=name,
            orca_running=lambda: self.orca_running[name],
        )

    def ud(self, m):
        return m.data_dir / "user" / "default"

    def test_presets_reach_the_other_machine(self):
        write(self.ud(self.laptop), "PLA", "210")
        write(self.ud(self.laptop), "0.2mm", "x", ptype="process")
        r1 = sync(self.laptop)
        self.assertEqual(len(r1.pushed), 2)
        r2 = sync(self.desktop)
        self.assertEqual(len(r2.pulled), 2)
        self.assertEqual(temps(self.ud(self.desktop)), temps(self.ud(self.laptop)))
        # and a second sync on either side has nothing to do
        self.assertTrue(sync(self.laptop).nothing_done())
        self.assertTrue(sync(self.desktop).nothing_done())

    def test_edits_and_deletes_flow_both_ways(self):
        write(self.ud(self.laptop), "PLA", "210")
        write(self.ud(self.laptop), "PETG", "240")
        sync(self.laptop), sync(self.desktop)
        write(self.ud(self.desktop), "PLA", "215")
        (self.ud(self.desktop) / "filament" / "PETG.json").unlink()
        (self.ud(self.desktop) / "filament" / "PETG.info").unlink()
        sync(self.desktop)
        sync(self.laptop)
        self.assertEqual(temps(self.ud(self.laptop)), {"filament/PLA": "215"})

    def test_conflict_keeps_both_and_converges(self):
        write(self.ud(self.laptop), "PLA", "210")
        sync(self.laptop), sync(self.desktop)
        write(self.ud(self.laptop), "PLA", "212")
        write(self.ud(self.desktop), "PLA", "218")
        sync(self.laptop)
        r = sync(self.desktop)
        self.assertEqual(len(r.conflicts), 1)
        sync(self.laptop)
        lap, desk = temps(self.ud(self.laptop)), temps(self.ud(self.desktop))
        self.assertEqual(desk["filament/PLA"], "218")  # desktop kept its own edit under the name
        copy = [k for k in desk if "conflict desktop" in k]
        self.assertEqual(len(copy), 1)
        self.assertEqual(desk[copy[0]], "212")  # laptop's edit kept as a copy
        self.assertEqual(lap, desk)  # and both machines converge on both versions
        self.assertTrue(sync(self.laptop).nothing_done())
        self.assertTrue(sync(self.desktop).nothing_done())

    def test_incoming_changes_wait_while_orca_is_open(self):
        write(self.ud(self.laptop), "PLA", "210")
        sync(self.laptop)
        self.orca_running["desktop"] = True
        write(self.ud(self.desktop), "Mine", "200")  # local pushes still go out
        r = sync(self.desktop)
        self.assertEqual(r.deferred, ["filament/PLA"])
        self.assertEqual(len(r.pushed), 1)
        self.assertNotIn("filament/PLA", temps(self.ud(self.desktop)))
        # not mistaken for a local delete next time round
        r = sync(self.desktop)
        self.assertEqual(r.deferred, ["filament/PLA"])
        self.assertIn("filament/PLA", temps(self.ud(self.laptop)))
        self.orca_running["desktop"] = False
        r = sync(self.desktop)
        self.assertEqual(r.pulled, ["filament/PLA"])
        self.assertEqual(temps(self.ud(self.desktop))["filament/PLA"], "210")

    def test_dry_run_changes_nothing(self):
        write(self.ud(self.laptop), "PLA", "210")
        r = sync(self.laptop, dry_run=True)
        self.assertEqual(r.pushed, ["filament/PLA"])
        self.assertEqual(sync(self.desktop).pulled, [])
        self.assertFalse((self.laptop.state_dir / "base.json").exists())

    def test_store_history_records_each_change(self):
        write(self.ud(self.laptop), "PLA", "210")
        sync(self.laptop)
        write(self.ud(self.laptop), "PLA", "211")
        sync(self.laptop)
        hist = self.laptop.store().history("filament/PLA")
        self.assertEqual(len(hist), 2)
        self.assertIn("laptop", hist[0]["author"])


    def test_switching_to_an_older_store_deletes_nothing_locally(self):
        from orca_config_cloud.sync import switch_remote
        write(self.ud(self.laptop), "PLA", "210")
        sync(self.laptop)
        older = self.root / "older.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.remote), str(older)], check=True)
        write(self.ud(self.laptop), "PETG", "240")
        sync(self.laptop)  # the store moves on; the copy at older.git does not have PETG
        self.laptop.remote_url = str(older)
        self.assertEqual(switch_remote(self.laptop), str(self.remote))
        r = sync(self.laptop)
        self.assertEqual((r.deleted_locally, r.pushed), ([], ["filament/PETG"]))
        self.assertEqual(temps(self.ud(self.laptop)), {"filament/PETG": "240", "filament/PLA": "210"})
        self.assertEqual(len(list(self.laptop.state_dir.glob("base.json.before-switch-*"))), 1)

    def test_switching_to_the_same_store_moved_keeps_the_base(self):
        from orca_config_cloud.sync import switch_remote
        write(self.ud(self.laptop), "PLA", "210")
        sync(self.laptop)
        moved = self.root / "moved.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.remote), str(moved)], check=True)
        self.laptop.remote_url = str(moved)
        switch_remote(self.laptop)
        self.assertTrue((self.laptop.state_dir / "base.json").exists())
        self.assertTrue(sync(self.laptop).nothing_done())


if __name__ == "__main__":
    unittest.main()
