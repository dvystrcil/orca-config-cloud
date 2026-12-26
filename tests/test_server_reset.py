"""#24 slice 3: "Forgot password?" by username, a mailed single-use link, and the reset page."""

import logging
import re
import unittest
import urllib.error
import urllib.request
from urllib.parse import urlencode

from orca_config_cloud.auth import RESET_TTL
from tests.server_helpers import EMAIL, PASSWORD, PUBLIC_URL, USERNAME, ServerCase, pkce_pair

NEW = "a brand new password"
SAME_RESPONSE = "If that account has an email address, a link is on its way."
DONE = "Password changed. Sign in again in OrcaSlicer."


class ResetCase(ServerCase):
    reset_by_email = True

    def call(self, method, path, form=None, headers=None):
        data = urlencode(form).encode() if form is not None else None
        hdrs = {"Content-Type": "application/x-www-form-urlencoded"} if form is not None else {}
        hdrs.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, dict(r.headers), r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, dict(e.headers), e.read().decode()

    def forgot(self, username=USERNAME, headers=None):
        st, _, body = self.call("POST", "/forgot", {"username": username}, headers)
        self.httpd.reset_mail.join()  # the lookup and the mail run off the request thread
        return st, body

    def link_token(self):
        self.assertEqual(len(self.mail.sent), 1, self.mail.sent)
        to, _, text = self.mail.sent[-1]
        self.assertEqual(to, EMAIL)
        m = re.search(re.escape(PUBLIC_URL) + r"/reset\?token=([A-Za-z0-9_-]+)", text)
        self.assertIsNotNone(m, text)
        return m.group(1)

    def post_reset(self, token, p1=NEW, p2=None, headers=None):
        return self.call("POST", "/reset", {"token": token, "password": p1,
                                            "password2": p1 if p2 is None else p2}, headers)

    def browser_origin(self, headers, page):
        """The Origin a browser sends when a form on this page posts to its own server.

        Fetch spec, "append a request Origin header": the policy no-referrer turns it into
        "null", even for a same-origin POST. The last policy set wins: the meta tag, if any.
        """
        meta = re.search(r'<meta name="referrer" content="([^"]+)"', page)
        policy = meta.group(1) if meta else headers.get("Referrer-Policy", "")
        return "null" if policy == "no-referrer" else self.base

    def can_log_in(self, password):
        _, challenge = pkce_pair()
        st, _ = self.request("POST", "/auth/v1/authorize", {"username": USERNAME, "password": password,
                                                            "code_challenge": challenge})
        return st == 200


class ForgotResetTest(ResetCase, unittest.TestCase):
    def test_reset_forgot_page_takes_a_username(self):
        st, headers, body = self.call("GET", "/forgot")
        self.assertEqual(st, 200)
        self.assertIn('name="username"', body)
        self.assertNotIn("email", body.split("<form", 1)[1].split("</form>")[0].lower())
        self.assertIn('href="/orcaslicer-login"', body)  # Back to sign in
        self.assertIn("Back to sign in", body)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])

    def test_reset_forgot_from_the_web_ui_goes_back_to_the_web_ui(self):
        _, _, body = self.call("GET", "/forgot?from=web")
        self.assertIn('href="/"', body)

    def test_reset_full_flow_mails_a_link_that_sets_the_password(self):
        st, body = self.forgot()
        self.assertEqual(st, 200)
        self.assertIn(SAME_RESPONSE, body)
        token = self.link_token()
        st, headers, page = self.call("GET", "/reset?" + urlencode({"token": token}))
        self.assertEqual(st, 200)
        self.assertEqual(headers["Referrer-Policy"], "same-origin")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(page.count('type="password"'), 2)
        st, headers, page = self.post_reset(token)
        self.assertEqual(st, 200)
        self.assertIn(DONE, page)
        self.assertEqual(headers["Referrer-Policy"], "same-origin")
        self.assertTrue(self.can_log_in(NEW))
        self.assertFalse(self.can_log_in(PASSWORD))

    def test_reset_forms_work_from_a_browser(self):
        _, headers, page = self.call("GET", "/forgot")
        st, body = self.forgot(headers={"Origin": self.browser_origin(headers, page)})
        self.assertEqual(st, 200, body)
        token = self.link_token()
        _, headers, page = self.call("GET", "/reset?" + urlencode({"token": token}))
        st, _, body = self.post_reset(token, headers={"Origin": self.browser_origin(headers, page)})
        self.assertEqual(st, 200, body)
        self.assertTrue(self.can_log_in(NEW))

    def test_reset_refuses_an_opaque_origin(self):
        self.assertEqual(self.forgot(headers={"Origin": "null"})[0], 403)
        self.assertEqual(self.mail.sent, [])

    def test_reset_signs_the_user_out_of_orcaslicer(self):
        session = self.login_session()
        self.clock.now += 5
        self.forgot()
        self.post_reset(self.link_token())
        st, _ = self.request("GET", "/api/v1/sync/pull", headers=self.bearer(session))
        self.assertEqual(st, 401)
        st, _ = self.request("POST", "/auth/v1/token?grant_type=refresh_token",
                             {"refresh_token": session["refresh_token"]})
        self.assertEqual(st, 400)

    def test_reset_unknown_user_and_user_without_email_get_the_same_response(self):
        known = self.forgot(USERNAME)
        self.assertEqual(len(self.mail.sent), 1)
        for name in ("nobody-here", "nomail", ""):
            self.assertEqual(self.forgot(name), known, name)
        self.assertEqual(len(self.mail.sent), 1, "no mail for an unknown user or one without email")

    def test_reset_link_never_comes_from_the_host_header(self):
        self.forgot(headers={"Host": "attacker.example.net", "X-Forwarded-Host": "attacker.example.net"})
        _, _, text = self.mail.sent[0]
        self.assertNotIn("attacker", text)
        self.assertIn(PUBLIC_URL + "/reset?token=", text)

    def test_reset_link_expires(self):
        self.forgot()
        token = self.link_token()
        self.clock.now += RESET_TTL
        st, _, page = self.call("GET", "/reset?" + urlencode({"token": token}))
        self.assertEqual(st, 400)
        self.assertNotIn('type="password"', page)
        st, _, page = self.post_reset(token)
        self.assertEqual(st, 400)
        self.assertNotIn(DONE, page)
        self.assertTrue(self.can_log_in(PASSWORD))

    def test_reset_link_cannot_be_reused(self):
        self.forgot()
        token = self.link_token()
        self.assertEqual(self.post_reset(token)[0], 200)
        st, _, page = self.post_reset(token, p1="third password")
        self.assertEqual(st, 400)
        self.assertTrue(self.can_log_in(NEW))

    def test_reset_mismatch_or_empty_changes_nothing_and_spends_the_link(self):
        for p1, p2 in ((NEW, NEW + "x"), ("", "")):
            self.mail.sent.clear()
            self.forgot()
            token = self.link_token()
            st, _, page = self.post_reset(token, p1, p2)
            self.assertEqual(st, 400)
            self.assertIn('href="/forgot"', page)
            self.assertTrue(self.can_log_in(PASSWORD))
            self.assertEqual(self.post_reset(token)[0], 400, "consumed on the first POST, right or wrong")

    def test_reset_page_checks_the_two_passwords_before_sending(self):
        # The link is spent by any POST, so the page itself refuses a mismatch first.
        self.forgot()
        _, _, page = self.call("GET", "/reset?" + urlencode({"token": self.link_token()}))
        self.assertIn("<script>", page)
        self.assertIn("required", page)

    def test_reset_cross_site_posts_are_refused(self):
        self.forgot()
        token = self.link_token()
        evil = {"Origin": "https://attacker.example.net"}
        self.assertEqual(self.call("POST", "/forgot", {"username": USERNAME}, evil)[0], 403)
        self.assertEqual(self.post_reset(token, headers=evil)[0], 403)
        self.assertEqual(self.post_reset(token)[0], 200, "a refused cross-site POST does not spend the link")

    def test_reset_tokens_never_reach_the_log(self):
        with self.assertLogs("orca_config_cloud", level="DEBUG") as logs:
            logging.getLogger("orca_config_cloud").debug("start")
            self.forgot()
            token = self.link_token()
            self.call("GET", "/reset?" + urlencode({"token": token}))
            self.post_reset(token)
        text = "\n".join(logs.output)
        self.assertIn("/reset", text)
        self.assertNotIn(token, text)
        self.assertNotIn(EMAIL, text)

    def test_reset_mail_failure_is_logged_without_address_or_token(self):
        import smtplib
        self.mail.fail = smtplib.SMTPRecipientsRefused({EMAIL: (550, b"no such user " + EMAIL.encode())})
        with self.assertLogs("orca_config_cloud", level="WARNING") as logs:
            st, body = self.forgot()
        self.assertIn(SAME_RESPONSE, body)
        text = "\n".join(logs.output)
        self.assertIn("reset mail", text)
        self.assertNotIn(EMAIL, text)
        self.assertNotIn("example.com", text)


class ResetRateLimitTest(ResetCase, unittest.TestCase):
    def test_reset_forgot_is_3_per_account_per_hour(self):
        self.httpd.trusted_proxies = 1
        for i in range(3):
            self.assertEqual(self.forgot(headers={"X-Forwarded-For": f"198.51.100.{i}"})[0], 200)
        st, headers, _ = self.call("POST", "/forgot", {"username": USERNAME}, {"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(st, 429)
        self.assertEqual(headers["Retry-After"], str(60 * 60))
        self.assertEqual(len(self.mail.sent), 3)
        self.clock.now += 60 * 60
        self.assertEqual(self.forgot(headers={"X-Forwarded-For": "203.0.113.9"})[0], 200)

    def test_reset_forgot_is_10_per_ip_per_hour_known_or_not(self):
        for i in range(10):
            self.assertEqual(self.forgot(f"someone-{i}")[0], 200)
        unknown, known = self.forgot("someone-else"), self.forgot(USERNAME)
        self.assertEqual(unknown[0], 429)
        self.assertEqual(unknown, known)
        self.assertEqual(self.mail.sent, [])

    def test_reset_post_is_10_per_ip_per_15_minutes(self):
        for _ in range(10):
            self.assertEqual(self.post_reset("guessed-token")[0], 400)
        self.forgot()
        token = self.link_token()
        st, headers, _ = self.post_reset(token)
        self.assertEqual(st, 429)
        self.assertEqual(headers["Retry-After"], str(15 * 60))
        self.assertTrue(self.can_log_in(PASSWORD), "a 429 spends nothing")
        self.clock.now += 15 * 60
        self.assertEqual(self.post_reset(token)[0], 200)


class ResetOffTest(ServerCase, unittest.TestCase):
    """Without mail configured, reset by email does not exist."""

    def test_reset_endpoints_are_404_without_mail(self):
        for method, path in (("GET", "/forgot"), ("POST", "/forgot"), ("GET", "/reset?token=x"),
                             ("POST", "/reset")):
            st, _ = self.request(method, path, body=b"" if method == "POST" else None, raw=True)
            self.assertEqual(st, 404, (method, path))


if __name__ == "__main__":
    unittest.main()


class ResetLinksTest(ResetCase, unittest.TestCase):
    def test_reset_login_page_links_forgot_under_sign_in(self):
        _, _, page = self.call("GET", "/orcaslicer-login")
        self.assertIn('href="/forgot"', page)
        self.assertIn("Forgot password?", page)
        self.assertLess(page.index('id="b"'), page.index('href="/forgot"'))

    def test_reset_web_ui_401_is_a_page_with_the_link(self):
        st, headers, page = self.call("GET", "/")
        self.assertEqual(st, 401)
        self.assertIn("Basic", headers["WWW-Authenticate"])
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn('href="/forgot?from=web"', page)

    def test_reset_web_ui_footer_links_forgot(self):
        st, _, page = self.call("GET", "/", headers=self.basic())
        self.assertEqual(st, 200)
        self.assertIn('href="/forgot?from=web"', page)
        st, _, page = self.call("GET", "/themes", headers=self.basic())
        self.assertIn('href="/forgot?from=web"', page)


class ResetLinksOffTest(ResetCase, unittest.TestCase):
    reset_by_email = False

    def test_reset_links_are_hidden_without_mail(self):
        for path, headers in (("/orcaslicer-login", None), ("/", None), ("/", self.basic())):
            _, _, page = self.call("GET", path, headers=headers)
            self.assertNotIn("/forgot", page, path)
            self.assertNotIn("Forgot", page, path)
