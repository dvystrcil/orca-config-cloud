import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from orca_config_cloud import cli


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data_dir = root / "copy" / "OrcaSlicer"
        f = self.data_dir / "user" / "default" / "filament"
        f.mkdir(parents=True)
        (f / "PLA.json").write_text(json.dumps({"name": "PLA"}))
        (f / "PLA.sync-conflict-20260405-183702-ABCDEF7.json").write_text("{}")
        (self.data_dir / "OrcaSlicer.conf").write_text(json.dumps({"app": {"preset_folder": ""}}))
        self.remote = root / "store.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.common = ["--orca-dir", str(self.data_dir), "--state-dir", str(root / "state"),
                       "--remote", str(self.remote), "--device", "laptop"]

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_user_folder_comes_from_orca_conf(self):
        self.assertEqual(cli.user_folder_from_conf(self.data_dir), "default")
        (self.data_dir / "OrcaSlicer.conf").write_text(json.dumps({"app": {"preset_folder": "u-123"}}))
        self.assertEqual(cli.user_folder_from_conf(self.data_dir), "u-123")

    def test_status_then_sync_then_log(self):
        code, out, _ = self.run_cli("status", *self.common, "--target-is-copy")
        self.assertEqual(code, 0)
        self.assertIn("push  filament/PLA", out)
        self.assertIn("Syncthing conflict leftover", out)
        code, out, _ = self.run_cli("sync", *self.common, "--target-is-copy")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("log", "filament/PLA", *self.common)
        self.assertIn("sync from laptop", out)

    def test_running_check_asks_about_this_orca_dir_only(self):
        # Another OrcaSlicer on the machine (e.g. in a container) must not hold this one back.
        seen = {}
        with mock.patch.object(cli, "sync", lambda m, dry_run: seen.setdefault("m", m) and None), \
                mock.patch.object(cli, "_print_report"), \
                mock.patch.object(cli, "orca_pids_using", side_effect=lambda d: []) as using:
            self.run_cli("sync", *self.common)
            self.assertFalse(seen["m"].orca_running())
        using.assert_called_once_with(self.data_dir)

    def test_changed_remote_is_an_error_until_switched(self):
        self.assertEqual(self.run_cli("sync", *self.common, "--target-is-copy")[0], 0)
        new = Path(self.tmp.name) / "new-store.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(new)], check=True)
        moved = [str(new) if a == str(self.remote) else a for a in self.common]

        code, out, err = self.run_cli("sync", *moved, "--target-is-copy")
        self.assertEqual(code, 2)
        self.assertIn(f"stored: {self.remote}", err)
        self.assertIn("--switch-remote", err)
        self.assertEqual(out, "")

        # status cannot switch: it changes nothing (argparse rejects the flag)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            cli.main(["status", *moved, "--switch-remote", "--target-is-copy"])

        code, out, err = self.run_cli("sync", *moved, "--switch-remote", "--target-is-copy")
        self.assertEqual(code, 0, err)
        self.assertIn(f"switched store: {self.remote} -> {new}", out)
        # the new store is empty: this machine's presets are pushed there, never deleted here
        self.assertIn("push  filament/PLA", out)
        self.assertTrue((self.data_dir / "user/default/filament/PLA.json").exists())
        self.assertIn("in sync", self.run_cli("sync", *moved, "--target-is-copy")[1])
        # and the old URL is now the mismatch
        self.assertEqual(self.run_cli("sync", *self.common, "--target-is-copy")[0], 2)

    def test_same_remote_again_is_unchanged(self):
        self.run_cli("sync", *self.common, "--target-is-copy")
        code, out, err = self.run_cli("sync", *self.common, "--target-is-copy")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("in sync", out)

    def test_refuses_target_is_copy_on_the_live_orca_dir(self):
        # A fake HOME, so that if the guard ever broke this test still could not touch the
        # real Orca dir.
        fake_home = Path(self.tmp.name) / "home"
        live = fake_home / ".var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer"
        (live / "user" / "default").mkdir(parents=True)
        args = ["--orca-dir", str(live)] + self.common[2:]
        with mock.patch.dict(os.environ, {"HOME": str(fake_home)}):
            code, _, err = self.run_cli("sync", *args, "--target-is-copy")
        self.assertEqual(code, 2)
        self.assertIn("live", err)


if __name__ == "__main__":
    unittest.main()
