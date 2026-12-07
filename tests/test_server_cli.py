"""The `serve` and `hash-password` commands: config loading and the token secret."""

import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from orca_config_cloud import cli
from orca_config_cloud.auth import verify_password


class ServerCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_hash_password_reads_stdin_and_prints_a_hash(self):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("s3cret\n")), redirect_stdout(out):
            self.assertEqual(cli.main(["hash-password", "--stdin"]), 0)
        self.assertTrue(verify_password("s3cret", out.getvalue().strip()))

    def test_users_file_is_loaded(self):
        f = self.tmp / "users.json"
        f.write_text(json.dumps({"users": [{"username": "a", "password_hash": "pbkdf2_sha256$1$x$y",
                                            "display_name": "A"}]}))
        users = cli.load_users(f)
        self.assertEqual([(u.username, u.display_name) for u in users], [("a", "A")])

    def test_users_file_without_users_is_an_error(self):
        f = self.tmp / "users.json"
        f.write_text(json.dumps({"users": []}))
        with self.assertRaises(SystemExit):
            cli.load_users(f)

    def test_secret_is_created_private_and_then_reused(self):
        f = self.tmp / "state" / "jwt-secret"
        first = cli.load_or_create_secret(f)
        self.assertGreaterEqual(len(first), 32)
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(cli.load_or_create_secret(f), first)


if __name__ == "__main__":
    unittest.main()
