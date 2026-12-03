import fcntl
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from orca_config_cloud import local
from orca_config_cloud.presets import Preset, parse_info, scan_user_dir


def P(name, content="v1", base_id="GFSL99"):
    body = {"name": name, "nozzle_temperature": [content]}
    return Preset("filament", name, json.dumps(body, indent=4).encode(), {"base_id": base_id})


class OrcaRunningTest(unittest.TestCase):
    def fake_proc(self, root, pid, argv):
        d = Path(root) / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")

    def test_detects_flatpak_and_native_orca(self):
        with tempfile.TemporaryDirectory() as root:
            self.fake_proc(root, 10, ["/app/bin/orca-slicer"])  # flatpak, as seen tonight
            self.fake_proc(root, 11, ["/usr/bin/bash", "-c", "grep orca-slicer"])  # mentions it, isn't it
            self.fake_proc(root, 12, ["/opt/OrcaSlicer/bin/OrcaSlicer", "--datadir", "x"])
            (Path(root) / "self").mkdir()  # non-numeric entries are ignored
            self.assertEqual(local.orca_pids(root), [10, 12])

    def test_nothing_running(self):
        with tempfile.TemporaryDirectory() as root:
            self.fake_proc(root, 10, ["/usr/bin/syncthing"])
            self.assertEqual(local.orca_pids(root), [])


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "OrcaSlicer"
        self.user_dir = self.data_dir / "user" / "default"
        (self.user_dir / "filament").mkdir(parents=True)
        self.backups = root / "backups"
        self.writer = local.LocalWriter(self.data_dir, "default", self.backups)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, p):
        # an .info as Orca writes it, with this machine's cloud ids
        info = f"sync_info = update\nuser_id = u1\nsetting_id = s1\nbase_id = {p.info['base_id']}\nupdated_time = 7\n"
        (self.user_dir / "filament" / f"{p.name}.json").write_bytes(p.json_bytes)
        (self.user_dir / "filament" / f"{p.name}.info").write_text(info)

    def test_write_new_preset_creates_json_and_info(self):
        p = P("New")
        done = self.writer.apply({p.key: p}, set(), expected={p.key: None})
        self.assertEqual(done, {p.key})
        self.assertEqual(scan_user_dir(self.user_dir), {p.key: p})
        info = parse_info((self.user_dir / "filament" / "New.info").read_text())
        self.assertEqual(info["setting_id"], "")
        self.assertEqual(info["base_id"], "GFSL99")

    def test_overwrite_keeps_cloud_ids_and_backs_up_old_version(self):
        old, new = P("A", "v1"), P("A", "v2", base_id="NEW")
        self.put(old)
        self.writer.apply({new.key: new}, set(), expected={new.key: old.digest()})
        self.assertEqual(scan_user_dir(self.user_dir)[new.key], new)
        info = parse_info((self.user_dir / "filament" / "A.info").read_text())
        self.assertEqual((info["setting_id"], info["user_id"], info["base_id"]), ("s1", "u1", "NEW"))
        backed_up = list(self.backups.rglob("A.json"))
        self.assertEqual(len(backed_up), 1)
        self.assertEqual(backed_up[0].read_bytes(), old.json_bytes)

    def test_delete_moves_files_to_backup(self):
        p = P("A")
        self.put(p)
        done = self.writer.apply({}, {p.key}, expected={p.key: p.digest()})
        self.assertEqual(done, {p.key})
        self.assertFalse((self.user_dir / "filament" / "A.json").exists())
        self.assertFalse((self.user_dir / "filament" / "A.info").exists())
        self.assertEqual(len(list(self.backups.rglob("A.json"))), 1)
        self.assertEqual(len(list(self.backups.rglob("A.info"))), 1)

    def test_skips_a_preset_that_changed_since_the_scan(self):
        planned_on, edited_meanwhile, incoming = P("A", "v1"), P("A", "edited"), P("A", "v2")
        self.put(edited_meanwhile)
        done = self.writer.apply({incoming.key: incoming}, set(), expected={incoming.key: planned_on.digest()})
        self.assertEqual(done, set())
        self.assertEqual(scan_user_dir(self.user_dir)[incoming.key], edited_meanwhile)

    def test_no_temp_files_left_behind(self):
        p = P("A")
        self.writer.apply({p.key: p}, set(), expected={p.key: None})
        self.assertEqual(sorted(f.name for f in (self.user_dir / "filament").iterdir()), ["A.info", "A.json"])

    def test_waits_for_orcas_user_lock(self):
        # Orca serialises preset file writes with flock(<data_dir>/user.lock)
        # (src/libslic3r/InstanceLock.cpp, Preset.cpp:146-149). We must wait for it too.
        lock_path = self.data_dir / "user.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        released = []

        def release():
            time.sleep(0.3)
            released.append(time.monotonic())
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        t = threading.Thread(target=release)
        t.start()
        p = P("A")
        self.writer.apply({p.key: p}, set(), expected={p.key: None})
        finished = time.monotonic()
        t.join()
        self.assertTrue(released and finished >= released[0])

    def test_gives_up_if_lock_is_never_released(self):
        lock_path = self.data_dir / "user.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            w = local.LocalWriter(self.data_dir, "default", self.backups, lock_timeout=0.2)
            p = P("A")
            with self.assertRaises(local.LockTimeout):
                w.apply({p.key: p}, set(), expected={p.key: None})
            self.assertFalse((self.user_dir / "filament" / "A.json").exists())
        finally:
            os.close(fd)


class LiveDirGuardTest(unittest.TestCase):
    def test_live_orca_dirs_are_recognised(self):
        home = Path.home()
        self.assertTrue(local.is_live_orca_dir(home / ".var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer"))
        self.assertTrue(local.is_live_orca_dir(home / ".config/OrcaSlicer"))
        self.assertTrue(local.is_live_orca_dir(home / ".config/OrcaSlicer/user/default"))
        self.assertFalse(local.is_live_orca_dir(Path(tempfile.gettempdir()) / "copy/OrcaSlicer"))


if __name__ == "__main__":
    unittest.main()
