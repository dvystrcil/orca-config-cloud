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


class OrcaUsingDirTest(unittest.TestCase):
    """orca_pids_using(data_dir): only the OrcaSlicer that has THIS data dir in use counts.

    The fake /proc mirrors what the kernel shows: readlink() of /proc/<pid>/cwd and fd/<n>
    gives the path inside the process's own mount namespace, and /proc/<pid>/root leads into
    that namespace (here: a symlink to "/" for a host process, or to a container rootfs)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proc = self.root / "proc"
        self.proc.mkdir()

    def tearDown(self):
        for d in self.proc.glob("*/fd"):
            d.chmod(0o755)
        self.tmp.cleanup()

    def data_dir(self, path):
        d = Path(path)
        (d / "log").mkdir(parents=True)
        (d / "cache").mkdir()
        (d / "OrcaSlicer.conf").write_text("{}")
        return d

    def fake(self, pid, argv, root="/", cwd=None, fds=()):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        os.symlink(root, d / "root")
        if cwd is not None:
            os.symlink(cwd, d / "cwd")
        (d / "fd").mkdir()
        for n, target in enumerate(fds):
            os.symlink(target, d / "fd" / str(n))
        return d

    def using(self, data_dir):
        return local.orca_pids_using(data_dir, self.proc)

    def test_host_orca_counts_only_for_its_own_dir(self):
        live = self.data_dir(self.root / "flatpak" / "OrcaSlicer")
        copy = self.data_dir(self.root / "scratch" / "OrcaSlicer")
        self.fake(10, ["/app/bin/orca-slicer"], cwd=str(live / "log"),
                  fds=["/dev/null", "socket:[123]", str(live / "log" / "debug.log.0") + " (deleted)",
                       str(live / "cache" / "1.lock")])
        (live / "cache" / "1.lock").write_text("")
        self.assertEqual(self.using(live), [10])
        self.assertEqual(self.using(copy), [])

    def test_container_orca_is_mapped_through_its_root(self):
        rootfs = self.root / "container-rootfs"
        ctr = self.data_dir(rootfs / "config/.config/OrcaSlicer")
        (ctr / "cache" / "9.lock").write_text("")
        laptop = self.data_dir(self.root / "laptop" / "OrcaSlicer")
        # a path that exists only inside the container: not resolvable from the host
        self.fake(20, ["/opt/orcaslicer/bin/orca-slicer"], root=str(rootfs),
                  cwd="/config/.config/OrcaSlicer/log", fds=["/config/.config/OrcaSlicer/cache/9.lock"])
        self.assertEqual(self.using(ctr), [20])
        self.assertEqual(self.using(laptop), [])

    def test_two_orcas_each_attributed_to_their_own_dir(self):
        rootfs = self.root / "container-rootfs"
        ctr = self.data_dir(rootfs / "config/.config/OrcaSlicer")
        live = self.data_dir(self.root / "flatpak" / "OrcaSlicer")
        self.fake(10, ["/app/bin/orca-slicer"], cwd=str(live / "log"))
        self.fake(20, ["/opt/orcaslicer/bin/orca-slicer"], root=str(rootfs), cwd="/config/.config/OrcaSlicer/log")
        self.fake(30, ["/usr/bin/bash", "-c", "orca-slicer"], cwd=str(live / "log"))  # not Orca
        self.assertEqual(self.using(live), [10])
        self.assertEqual(self.using(ctr), [20])

    def test_unreadable_process_counts_as_using_the_dir(self):
        # another user's Orca: /proc/<pid>/cwd and fd/ cannot be read, so we cannot rule it out
        copy = self.data_dir(self.root / "scratch" / "OrcaSlicer")
        d = self.fake(40, ["/usr/bin/orca-slicer"])
        (d / "fd").chmod(0)
        if os.access(d / "fd", os.R_OK):
            self.skipTest("running as root: permissions are not enforced")
        self.assertEqual(self.using(copy), [40])

    def test_orca_with_no_data_dir_in_sight_counts_as_using_the_dir(self):
        # e.g. just started: cwd is where it was launched and nothing under a data dir is open
        copy = self.data_dir(self.root / "scratch" / "OrcaSlicer")
        home = self.root / "home"
        home.mkdir()
        self.fake(50, ["/usr/bin/orca-slicer"], cwd=str(home), fds=["/dev/null"])
        self.assertEqual(self.using(copy), [50])

    def test_every_orca_counts_when_the_data_dir_cannot_be_read(self):
        live = self.data_dir(self.root / "flatpak" / "OrcaSlicer")
        self.fake(10, ["/app/bin/orca-slicer"], cwd=str(live / "log"))
        self.assertEqual(self.using(self.root / "missing" / "OrcaSlicer"), [10])

    def test_vanished_process_is_ignored(self):
        copy = self.data_dir(self.root / "scratch" / "OrcaSlicer")
        d = self.proc / "60"
        d.mkdir()  # exited between listing /proc and reading it: no cmdline any more
        self.assertEqual(self.using(copy), [])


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
