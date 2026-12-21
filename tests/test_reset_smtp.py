"""#24 slice 3: the SMTP sender for reset mail and the `serve` settings that turn it on."""

import io
import json
import logging
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from orca_config_cloud import cli
from orca_config_cloud.mailer import SmtpSender


class ResetSmtpSenderTest(unittest.TestCase):
    def send(self, port, user="mailer", password="pw"):
        s = SmtpSender("smtp.example.com", port, user, password, "orca@example.com")
        with mock.patch("smtplib.SMTP") as plain, mock.patch("smtplib.SMTP_SSL") as tls:
            s.send("alice@example.com", "Subject here", "body text")
        return plain, tls

    def test_reset_smtp_587_uses_starttls_then_logs_in(self):
        plain, tls = self.send(587)
        tls.assert_not_called()
        self.assertEqual(plain.call_args.args[:2], ("smtp.example.com", 587))
        conn = plain.return_value.__enter__.return_value
        conn.starttls.assert_called_once()
        self.assertIsNotNone(conn.starttls.call_args.kwargs.get("context"))
        conn.login.assert_called_once_with("mailer", "pw")
        msg = conn.send_message.call_args.args[0]
        self.assertEqual((msg["From"], msg["To"], msg["Subject"]),
                         ("orca@example.com", "alice@example.com", "Subject here"))
        self.assertIn("body text", msg.get_content())
        names = [c[0] for c in conn.method_calls]
        self.assertLess(names.index("starttls"), names.index("login"))

    def test_reset_smtp_465_is_implicit_tls(self):
        plain, tls = self.send(465)
        plain.assert_not_called()
        self.assertEqual(tls.call_args.args[:2], ("smtp.example.com", 465))
        self.assertIsNotNone(tls.call_args.kwargs.get("context"))
        tls.return_value.__enter__.return_value.starttls.assert_not_called()

    def test_reset_smtp_without_a_user_does_not_log_in(self):
        plain, _ = self.send(587, user=None, password=None)
        plain.return_value.__enter__.return_value.login.assert_not_called()


class ResetServeSettingsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.users = self.tmp / "users.json"
        self.users.write_text(json.dumps({"users": [{"username": "a", "password_hash": "pbkdf2_sha256$1$x$y"}]}))
        self.pwfile = self.tmp / "smtp-password"
        self.pwfile.write_text("s3cret\n")

    def tearDown(self):
        self._tmp.cleanup()

    def serve(self, *extra, environ=None):
        argv = ["serve", "--store", str(self.tmp / "store.git"), "--users", str(self.users),
                "--state-dir", str(self.tmp / "state"), *extra]
        err = io.StringIO()
        with mock.patch("orca_config_cloud.server.serve") as serve, redirect_stderr(err), \
                mock.patch.dict("os.environ", environ or {}, clear=True), \
                self.assertLogs("orca_config_cloud", level="INFO") as logs:
            logging.getLogger("orca_config_cloud").info("start")
            rc = cli.main(argv)
        return rc, serve, err.getvalue(), "\n".join(logs.output)

    def test_reset_off_by_default(self):
        rc, serve, _, logs = self.serve()
        self.assertEqual(rc, 0)
        self.assertIsNone(serve.call_args.kwargs["mail_sender"])
        self.assertIn("password reset by email: off", logs)

    def test_reset_on_with_flags(self):
        rc, serve, _, logs = self.serve("--smtp-host", "smtp.example.com", "--smtp-port", "465",
                                        "--smtp-user", "mailer", "--smtp-password-file", str(self.pwfile),
                                        "--mail-from", "orca@example.com", "--public-url", "https://orca.example.com")
        self.assertEqual(rc, 0)
        s = serve.call_args.kwargs["mail_sender"]
        self.assertIsInstance(s, SmtpSender)
        self.assertEqual((s.host, s.port, s.user, s.password, s.mail_from),
                         ("smtp.example.com", 465, "mailer", "s3cret", "orca@example.com"))
        self.assertEqual(serve.call_args.kwargs["public_url"], "https://orca.example.com")
        self.assertIn("password reset by email: on", logs)
        self.assertNotIn("s3cret", logs)

    def test_reset_settings_from_the_environment(self):
        env = {"ORCA_CLOUD_SMTP_HOST": "smtp.example.com", "ORCA_CLOUD_SMTP_USER": "mailer",
               "ORCA_CLOUD_SMTP_PASSWORD_FILE": str(self.pwfile), "ORCA_CLOUD_MAIL_FROM": "orca@example.com",
               "ORCA_CLOUD_PUBLIC_URL": "https://orca.example.com/"}
        rc, serve, _, _ = self.serve(environ=env)
        self.assertEqual(rc, 0)
        s = serve.call_args.kwargs["mail_sender"]
        self.assertEqual((s.port, s.password), (587, "s3cret"))  # 587 STARTTLS by default
        self.assertEqual(serve.call_args.kwargs["public_url"], "https://orca.example.com/")

    def test_reset_smtp_host_without_public_url_exits_2(self):
        rc, serve, err, _ = self.serve("--smtp-host", "smtp.example.com", "--mail-from", "orca@example.com")
        self.assertEqual(rc, 2)
        serve.assert_not_called()
        self.assertIn("ORCA_CLOUD_PUBLIC_URL", err)

    def test_reset_smtp_host_without_mail_from_exits_2(self):
        rc, serve, err, _ = self.serve("--smtp-host", "smtp.example.com", "--public-url", "https://orca.example.com")
        self.assertEqual(rc, 2)
        serve.assert_not_called()
        self.assertIn("ORCA_CLOUD_MAIL_FROM", err)

    def test_reset_public_url_must_be_http_or_https(self):
        rc, serve, _, _ = self.serve("--smtp-host", "smtp.example.com", "--mail-from", "orca@example.com",
                                     "--public-url", "orca.example.com")
        self.assertEqual(rc, 2)
        serve.assert_not_called()

    def test_reset_unreadable_password_file_exits_2(self):
        rc, serve, _, _ = self.serve("--smtp-host", "smtp.example.com", "--mail-from", "orca@example.com",
                                     "--public-url", "https://orca.example.com",
                                     "--smtp-password-file", str(self.tmp / "missing"))
        self.assertEqual(rc, 2)
        serve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
