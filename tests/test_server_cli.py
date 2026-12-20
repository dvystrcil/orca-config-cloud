"""The `serve` and `hash-password` commands: config loading and the token secret."""

import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from orca_config_cloud import cli
from orca_config_cloud.auth import Auth, hash_password, verify_password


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

    def test_hash_password_stdin_reads_one_line_and_does_not_prompt(self):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("s3cret\n")), mock.patch("getpass.getpass") as gp, \
                redirect_stdout(out):
            self.assertEqual(cli.main(["hash-password", "--stdin"]), 0)
        gp.assert_not_called()
        self.assertTrue(verify_password("s3cret", out.getvalue().strip()))

    def test_hash_password_prompt_asks_twice_and_prints_a_hash_when_they_match(self):
        out = io.StringIO()
        with mock.patch("getpass.getpass", side_effect=["s3cret", "s3cret"]) as gp, redirect_stdout(out):
            self.assertEqual(cli.main(["hash-password"]), 0)
        self.assertEqual([c.args[0] for c in gp.call_args_list], ["Password: ", "Password again: "])
        h = out.getvalue().strip()
        self.assertTrue(h.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_password("s3cret", h))

    def test_hash_password_prompt_mismatch_prints_no_hash_and_fails(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("getpass.getpass", side_effect=["s3cret", "s3cert"]), redirect_stdout(out), \
                redirect_stderr(err):
            rc = cli.main(["hash-password"])
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("do not match", err.getvalue())

    # -- set-password (#24) -----------------------------------------------------------------
    def users_file(self):
        f = self.tmp / "users.json"
        f.write_text(json.dumps({"users": [{"username": "alice",
                                            "password_hash": hash_password("old", iterations=1000)}]}))
        return f

    def set_password(self, *extra, stdin=None, prompts=None):
        argv = ["set-password", *extra]
        err = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin or "")), \
                mock.patch("getpass.getpass", side_effect=prompts or []) as gp, \
                redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = cli.main(argv)
        return rc, gp, err.getvalue()

    def login_works(self, users, password):
        a = Auth(cli.load_users(users), b"k" * 32, self.tmp / "state" / "auth-state.json")
        return a.check_password("alice", password) is not None

    def test_set_password_from_stdin_writes_the_state_dir(self):
        users = self.users_file()
        rc, gp, _ = self.set_password("alice", "--users", str(users), "--state-dir", str(self.tmp / "state"),
                                      "--stdin", stdin="new pw\n")
        self.assertEqual(rc, 0)
        gp.assert_not_called()
        self.assertTrue(self.login_works(users, "new pw"))
        self.assertFalse(self.login_works(users, "old"))
        mode = stat.S_IMODE((self.tmp / "state" / "passwords.json").stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_set_password_prompts_twice(self):
        users = self.users_file()
        rc, gp, _ = self.set_password("alice", "--users", str(users), "--state-dir", str(self.tmp / "state"),
                                      prompts=["new pw", "new pw"])
        self.assertEqual(rc, 0)
        self.assertEqual(gp.call_count, 2)
        self.assertTrue(self.login_works(users, "new pw"))

    def test_set_password_prompt_mismatch_changes_nothing(self):
        users = self.users_file()
        rc, _, err = self.set_password("alice", "--users", str(users), "--state-dir", str(self.tmp / "state"),
                                       prompts=["new pw", "new pq"])
        self.assertEqual(rc, 2)
        self.assertIn("do not match", err)
        self.assertFalse((self.tmp / "state" / "passwords.json").exists())

    def test_set_password_refuses_an_unknown_user_before_asking(self):
        users = self.users_file()
        rc, gp, err = self.set_password("mallory", "--users", str(users), "--state-dir", str(self.tmp / "state"),
                                        prompts=["x", "x"])
        self.assertEqual(rc, 2)
        self.assertIn("mallory", err)
        gp.assert_not_called()
        self.assertFalse((self.tmp / "state" / "passwords.json").exists())

    def test_set_password_refuses_an_empty_password(self):
        users = self.users_file()
        rc, _, _ = self.set_password("alice", "--users", str(users), "--state-dir", str(self.tmp / "state"),
                                     "--stdin", stdin="\n")
        self.assertEqual(rc, 2)
        self.assertFalse((self.tmp / "state" / "passwords.json").exists())

    def test_set_password_finds_users_and_state_dir_in_the_environment(self):
        # In the container (kubectl exec / docker compose exec) only the user name is typed.
        users = self.users_file()
        env = {"ORCA_CLOUD_USERS": str(users), "ORCA_CLOUD_STATE_DIR": str(self.tmp / "state")}
        with mock.patch.dict("os.environ", env):
            rc, _, _ = self.set_password("alice", "--stdin", stdin="new pw\n")
        self.assertEqual(rc, 0)
        self.assertTrue(self.login_works(users, "new pw"))

    def test_serve_keeps_imported_themes_in_the_state_dir_not_the_store(self):
        users = self.tmp / "users.json"
        users.write_text(json.dumps({"users": [{"username": "a", "password_hash": "pbkdf2_sha256$1$x$y"}]}))
        with mock.patch("orca_config_cloud.server.serve") as serve, redirect_stderr(io.StringIO()):
            cli.main(["serve", "--store", str(self.tmp / "store.git"), "--users", str(users),
                      "--state-dir", str(self.tmp / "state")])
        self.assertEqual(serve.call_args.kwargs["themes_dir"], self.tmp / "state" / "themes")

    def test_serve_passes_trusted_proxies_from_flag_or_environment(self):
        users = self.tmp / "users.json"
        users.write_text(json.dumps({"users": [{"username": "a", "password_hash": "pbkdf2_sha256$1$x$y"}]}))
        base = ["serve", "--store", str(self.tmp / "store.git"), "--users", str(users),
                "--state-dir", str(self.tmp / "state")]
        for argv, environ, want in ((base, {}, 0), (base + ["--trusted-proxies", "2"], {}, 2),
                                    (base, {"ORCA_CLOUD_TRUSTED_PROXIES": "1"}, 1)):
            with mock.patch("orca_config_cloud.server.serve") as serve, redirect_stderr(io.StringIO()), \
                    mock.patch.dict("os.environ", environ):
                cli.main(argv)
            self.assertEqual(serve.call_args.kwargs["trusted_proxies"], want, (argv, environ))

    def test_users_file_is_loaded(self):
        f = self.tmp / "users.json"
        f.write_text(json.dumps({"users": [{"username": "a", "password_hash": "pbkdf2_sha256$1$x$y",
                                            "display_name": "A"}]}))
        users = cli.load_users(f)
        self.assertEqual([(u.username, u.display_name) for u in users], [("a", "A")])

    def test_users_file_email_is_optional(self):
        f = self.tmp / "users.json"
        f.write_text(json.dumps({"users": [
            {"username": "a", "password_hash": "pbkdf2_sha256$1$x$y", "email": "a@example.com"},
            {"username": "b", "password_hash": "pbkdf2_sha256$1$x$y"}]}))
        self.assertEqual([u.email for u in cli.load_users(f)], ["a@example.com", ""])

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

    def test_jwt_secret_file_is_read_and_never_written(self):
        f = self.tmp / "jwt-secret"
        f.write_text("ab" * 32 + "\n")
        args = cli._parser().parse_args(["serve", "--store", "s", "--users", "u", "--state-dir", str(self.tmp / "st"),
                                         "--jwt-secret-file", str(f)])
        self.assertEqual(cli.jwt_secret(args), bytes.fromhex("ab" * 32))
        self.assertFalse((self.tmp / "st" / "jwt-secret").exists())

    def test_a_missing_or_short_jwt_secret_file_is_an_error(self):
        args = cli._parser().parse_args(["serve", "--store", "s", "--users", "u",
                                         "--jwt-secret-file", str(self.tmp / "nope")])
        with self.assertRaises(SystemExit):
            cli.jwt_secret(args)
        (self.tmp / "short").write_text("abcd\n")
        args.jwt_secret_file = self.tmp / "short"
        with self.assertRaises(SystemExit):
            cli.jwt_secret(args)

    def test_without_a_jwt_secret_file_one_is_made_in_the_state_dir(self):
        args = cli._parser().parse_args(["serve", "--store", "s", "--users", "u", "--state-dir", str(self.tmp / "st")])
        got = cli.jwt_secret(args)
        self.assertEqual(got, bytes.fromhex((self.tmp / "st" / "jwt-secret").read_text().strip()))

    def test_serve_settings_can_come_from_the_environment(self):
        env = {"ORCA_CLOUD_LISTEN": "0.0.0.0:9000", "ORCA_CLOUD_STORE": "/data/store.git",
               "ORCA_CLOUD_USERS": "/etc/occ/users.json", "ORCA_CLOUD_STATE_DIR": "/data/state",
               "ORCA_CLOUD_PROFILES_DIR": "/opt/profiles", "ORCA_CLOUD_MIRROR": "ssh://git@nas/x.git",
               "ORCA_CLOUD_MIRROR_SSH_KEY": "/k/id", "ORCA_CLOUD_MIRROR_KNOWN_HOSTS": "/k/kh",
               "ORCA_CLOUD_JWT_SECRET_FILE": "/s/jwt"}
        with mock.patch.dict("os.environ", env):
            a = cli._parser().parse_args(["serve"])
        self.assertEqual((a.listen, str(a.store), str(a.users), str(a.state_dir), str(a.profiles_dir), a.mirror,
                          str(a.mirror_ssh_key), str(a.mirror_known_hosts), str(a.jwt_secret_file)),
                         tuple(env.values()))
        with mock.patch.dict("os.environ", env):
            a = cli._parser().parse_args(["serve", "--listen", "127.0.0.1:1"])
        self.assertEqual(a.listen, "127.0.0.1:1")  # a flag wins over the environment

    def test_serve_without_store_or_users_anywhere_is_an_error(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(SystemExit), \
                redirect_stderr(io.StringIO()):
            cli.main(["serve"])


if __name__ == "__main__":
    unittest.main()
