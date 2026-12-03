import json
import os
import tempfile
import unittest
from pathlib import Path

from orca_config_cloud import presets


def write_preset(user_dir: Path, ptype: str, name: str, extra=None, info=None):
    d = user_dir / ptype
    d.mkdir(parents=True, exist_ok=True)
    body = {"name": name, "from": "User", "inherits": "Generic PLA"}
    body[presets.SELF_NAME_KEYS[ptype]] = [name] if ptype == "filament" else name
    body.update(extra or {})
    (d / f"{name}.json").write_text(json.dumps(body, indent=4))
    if info is not None:
        (d / f"{name}.info").write_text(info)


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.user_dir = Path(self.tmp.name) / "user" / "default"

    def tearDown(self):
        self.tmp.cleanup()

    def test_scans_every_type_with_portable_info(self):
        write_preset(self.user_dir, "filament", "My PLA", info="sync_info = update\nuser_id = u\nsetting_id = s\nbase_id = GFSL99\nupdated_time = 5\n")
        write_preset(self.user_dir, "process", "0.2mm fast")
        write_preset(self.user_dir, "machine", "My Printer 0.4 nozzle")
        found = presets.scan_user_dir(self.user_dir)
        self.assertEqual(sorted(found), ["filament/My PLA", "machine/My Printer 0.4 nozzle", "process/0.2mm fast"])
        self.assertEqual(found["filament/My PLA"].info, {"base_id": "GFSL99"})
        self.assertEqual(found["process/0.2mm fast"].info, {"base_id": ""})

    def test_skips_volatile_and_foreign_files(self):
        write_preset(self.user_dir, "filament", "My PLA")
        f = self.user_dir / "filament"
        (f / "My PLA.sync-conflict-20260405-183702-ABCDEF7.json").write_text("{}")
        (f / "notes.txt").write_text("x")
        (f / "orphan.info").write_text("base_id = X\n")  # an .info without its preset
        (f / ".hidden.json").write_text("{}")
        (f / "My PLA.json.tmp").write_text("{}")
        (f / "_local").mkdir()  # bundle folders are synced by Orca via bundle_id, not here
        (f / "_local" / "b.json").write_text("{}")
        (self.user_dir.parent.parent / "OrcaSlicer.conf").write_text("{}")
        self.assertEqual(sorted(presets.scan_user_dir(self.user_dir)), ["filament/My PLA"])

    def test_reports_syncthing_conflict_leftovers(self):
        write_preset(self.user_dir, "filament", "My PLA")
        (self.user_dir / "filament" / "My PLA.sync-conflict-20260405-183702-ABCDEF7.json").write_text("{}")
        self.assertEqual(
            presets.find_sync_conflicts(self.user_dir),
            ["filament/My PLA.sync-conflict-20260405-183702-ABCDEF7.json"],
        )

    def test_missing_type_dirs_are_fine(self):
        self.user_dir.mkdir(parents=True)
        self.assertEqual(presets.scan_user_dir(self.user_dir), {})


class ConflictCopyTest(unittest.TestCase):
    def test_conflict_copy_renames_the_preset_everywhere_it_names_itself(self):
        body = {"name": "My PLA", "filament_settings_id": ["My PLA"], "inherits": "Generic PLA", "setting_id": "abc"}
        p = presets.Preset("filament", "My PLA", json.dumps(body, indent=4).encode(), {"base_id": "GFSL99"})
        c = presets.conflict_copy(p, "laptop", "20261203-031500")
        self.assertEqual(c.name, "My PLA (conflict laptop 20261203-031500)")
        self.assertEqual(c.key, "filament/My PLA (conflict laptop 20261203-031500)")
        out = json.loads(c.json_bytes)
        self.assertEqual(out["name"], c.name)
        self.assertEqual(out["filament_settings_id"], [c.name])
        self.assertEqual(out["inherits"], "Generic PLA")  # the parent is unchanged
        self.assertNotIn("setting_id", out)  # never two presets with one cloud id
        self.assertEqual(c.info, {"base_id": "GFSL99"})

    def test_process_and_machine_self_name_are_strings(self):
        body = {"name": "fast", "print_settings_id": "fast"}
        p = presets.Preset("process", "fast", json.dumps(body).encode(), {})
        out = json.loads(presets.conflict_copy(p, "pc", "t").json_bytes)
        self.assertEqual(out["print_settings_id"], "fast (conflict pc t)")


if __name__ == "__main__":
    unittest.main()
