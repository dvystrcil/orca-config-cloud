"""#9 owner decision 1: every server commit that writes, renames or deletes a profile also
keeps presets/<type>/<name>.json + .info (Orca's on-disk form, what vt350's
import_presets.py reads) in step, in the same commit."""

import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from orca_config_cloud.cloudstore import ProfileStore
from orca_config_cloud.overrides import SystemProfiles
from tests.server_helpers import FakeClock

FIX = Path(__file__).parent / "fixtures" / "ondisk"


def content(name="My PLA", **extra):
    return {"name": name, "type": "filament", "inherits": "Generic PLA @System", "version": "2.5.0.3",
            "base_id": "GFSL99", "nozzle_temperature": "215,220"} | extra


class PresetsTreeTest(unittest.TestCase):
    system = SystemProfiles(FIX / "profiles", require=True)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name) / "store.git"
        self.store = ProfileStore(self.repo, clock=FakeClock(), system=self.system)

    def tearDown(self):
        self._tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "--git-dir", str(self.repo), *args], capture_output=True, text=True,
                              check=True).stdout

    def files(self):
        return set(self.git("ls-tree", "-r", "--name-only", "main", "--", "presets").split("\n")) - {""}

    def show(self, path):
        return self.git("show", f"main:{path}")

    def test_a_push_writes_the_preset_file_and_info_in_the_same_commit(self):
        st, _ = self.store.push(str(uuid.uuid4()), "My PLA", content())
        self.assertEqual(st, 200)
        self.assertEqual(self.files(), {"presets/filament/My PLA.json", "presets/filament/My PLA.info"})
        body = json.loads(self.show("presets/filament/My PLA.json"))
        self.assertEqual(body["nozzle_temperature"], ["215", "220"])
        self.assertEqual(body["from"], "User")
        self.assertEqual(self.show("presets/filament/My PLA.info"), "base_id = GFSL99\n")
        self.assertEqual(self.git("rev-list", "--count", "main").strip(), "1")

    def test_an_update_rewrites_it(self):
        pid = str(uuid.uuid4())
        _, rec = self.store.push(pid, "My PLA", content())
        self.store.push(pid, "My PLA", content(nozzle_temperature="230,230"), rec["updated_time"])
        self.assertEqual(json.loads(self.show("presets/filament/My PLA.json"))["nozzle_temperature"], ["230", "230"])

    def test_a_rename_moves_it(self):
        pid = str(uuid.uuid4())
        _, rec = self.store.push(pid, "My PLA", content())
        self.store.push(pid, "Better PLA", content("Better PLA"), rec["updated_time"])
        self.assertEqual(self.files(), {"presets/filament/Better PLA.json", "presets/filament/Better PLA.info"})
        self.assertEqual(json.loads(self.show("presets/filament/Better PLA.json"))["name"], "Better PLA")

    def test_a_type_change_moves_it_between_folders(self):
        pid = str(uuid.uuid4())
        _, rec = self.store.push(pid, "Thing", content("Thing"))
        self.store.push(pid, "Thing", {"name": "Thing", "type": "print", "version": "2.5.0.3",
                                       "inherits": "0.20mm Standard @Test", "wall_loops": "4"},
                        rec["updated_time"])
        self.assertEqual(self.files(), {"presets/process/Thing.json", "presets/process/Thing.info"})

    def test_a_delete_removes_it(self):
        pid = str(uuid.uuid4())
        self.store.push(pid, "My PLA", content())
        self.store.delete(pid)
        self.assertEqual(self.files(), set())

    def test_a_revert_rewrites_it_to_the_old_version(self):
        pid = str(uuid.uuid4())
        _, rec = self.store.push(pid, "My PLA", content())
        first = self.git("rev-parse", "main").strip()
        self.store.push(pid, "My PLA", content(nozzle_temperature="230,230"), rec["updated_time"])
        self.store.revert(pid, first)
        self.assertEqual(json.loads(self.show("presets/filament/My PLA.json"))["nozzle_temperature"], ["215", "220"])

    def test_a_file_seeded_by_the_old_sync_tool_is_overwritten_in_place(self):
        # The NAS history: presets/ as the timer-based sync tool wrote them (CRLF, 4 spaces,
        # Orca's old bookkeeping kept out of the .info), and another preset nobody touches.
        old = {"presets/filament/My PLA.json": b'{\r\n    "name": "My PLA"\r\n}\r\n',
               "presets/filament/My PLA.info": b"base_id = GFSL99\n",
               "presets/process/Untouched.json": b'{\n\t"name": "Untouched"\n}\n',
               "presets/process/Untouched.info": b"base_id = \n"}
        self.store._commit(old, [], "sync from laptop")
        self.store.push(str(uuid.uuid4()), "My PLA", content())
        self.assertEqual(self.files(), set(old))
        mine = self.show("presets/filament/My PLA.json")
        self.assertIn('\n\t"from": "User",\n', mine)
        self.assertNotIn("\r", mine)
        self.assertEqual(self.show("presets/process/Untouched.json"), '{\n\t"name": "Untouched"\n}\n')

    def test_a_name_that_cannot_be_a_file_name_skips_presets_but_still_syncs(self):
        with self.assertLogs("orca_config_cloud.cloudstore", "WARNING"):
            st, _ = self.store.push(str(uuid.uuid4()), "PLA 1/2", content("PLA 1/2"))
        self.assertEqual(st, 200)
        self.assertEqual(self.files(), set())
        self.assertIn("profiles/filament/PLA 1%2F2.json", self.git("ls-tree", "-r", "--name-only", "main"))

    def test_without_system_profiles_the_file_is_still_written(self):
        store = ProfileStore(Path(self._tmp.name) / "other.git", clock=FakeClock())
        store.push(str(uuid.uuid4()), "My PLA", content())
        out = subprocess.run(["git", "--git-dir", str(store.repo_dir), "show", "main:presets/filament/My PLA.json"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out)["nozzle_temperature"], ["215", "220"])


if __name__ == "__main__":
    unittest.main()


class CliTest(unittest.TestCase):
    def test_serve_gives_the_store_the_system_profiles(self):
        from orca_config_cloud import cli

        with tempfile.TemporaryDirectory() as tmp:
            args = cli._parser().parse_args(["serve", "--store", f"{tmp}/s.git", "--users", "u.json",
                                             "--profiles-dir", str(FIX / "profiles")])
            store, mirror = cli.open_store(args)
            self.assertIsNone(mirror)
            self.assertIsNotNone(store.system.find("filament", "Generic PLA @System"))
