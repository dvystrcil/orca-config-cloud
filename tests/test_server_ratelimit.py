"""Rate limits on the running server (#24 slice 2): login failures over the API and the web UI."""

import json
import unittest
import urllib.error
import urllib.request

from tests.server_helpers import PASSWORD, USERNAME, ServerCase, pkce_pair


class LoginRateLimitTest(ServerCase, unittest.TestCase):
    def authorize(self, username=USERNAME, password=PASSWORD, headers=None):
        _, challenge = pkce_pair()
        return self.request("POST", "/auth/v1/authorize", {
            "username": username, "password": password,
            "code_challenge": challenge, "code_challenge_method": "S256"}, headers=headers, raw=True)

    def raw_headers(self, method, path, headers, data=None):
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, dict(r.headers), r.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, dict(e.headers), e.read().decode()

    def test_the_11th_failure_from_one_ip_is_429_with_retry_after(self):
        for _ in range(10):
            self.assertEqual(self.authorize(password="wrong")[0], 401)
        st, body = self.authorize(password="wrong")
        self.assertEqual(st, 429)
        self.assertIn("too_many_requests", body)
        # blocked means blocked: the right password is refused too, so 429 tells nothing
        self.assertEqual(self.authorize()[0], 429)
        self.clock.now += 15 * 60
        self.assertEqual(self.authorize()[0], 200)

    def test_success_does_not_count(self):
        for _ in range(30):
            self.assertEqual(self.authorize()[0], 200)
        for _ in range(10):
            self.assertEqual(self.authorize(password="wrong")[0], 401)
        self.assertEqual(self.authorize(password="wrong")[0], 429)

    def test_429_body_is_the_same_for_known_and_unknown_users(self):
        for _ in range(10):
            self.authorize(username="nobody-here", password="wrong")  # unknown users count per IP
        known, unknown = self.authorize(password="wrong"), self.authorize(username="nobody-here")
        self.assertEqual(known, unknown)
        self.assertEqual(known[0], 429)

    def test_forwarded_for_is_ignored_unless_proxies_are_trusted(self):
        for i in range(10):
            self.authorize(password="wrong", headers={"X-Forwarded-For": f"203.0.113.{i}"})
        st, _ = self.authorize(password="wrong", headers={"X-Forwarded-For": "198.51.100.1"})
        self.assertEqual(st, 429)

    def test_with_a_trusted_proxy_each_forwarded_client_has_its_own_count(self):
        self.httpd.trusted_proxies = 1
        for _ in range(10):
            self.authorize(password="wrong", headers={"X-Forwarded-For": "203.0.113.5"})
        self.assertEqual(self.authorize(password="wrong", headers={"X-Forwarded-For": "203.0.113.5"})[0], 429)
        # a forged left-hand entry does not escape: the proxy appended the real address
        self.assertEqual(self.authorize(password="wrong",
                                        headers={"X-Forwarded-For": "198.51.100.9, 203.0.113.5"})[0], 429)
        self.assertEqual(self.authorize(password="wrong", headers={"X-Forwarded-For": "198.51.100.9"})[0], 401)

    def test_account_backstop_is_50_failures_per_hour_across_ips(self):
        self.httpd.trusted_proxies = 1
        for i in range(50):
            self.authorize(password="wrong", headers={"X-Forwarded-For": f"198.51.100.{i}"})
        self.assertEqual(self.authorize(headers={"X-Forwarded-For": "203.0.113.200"})[0], 429)
        self.assertEqual(self.authorize(username="someone-else", password="wrong",
                                        headers={"X-Forwarded-For": "203.0.113.200"})[0], 401)

    def test_web_ui_basic_auth_failures_count_and_answer_429(self):
        for _ in range(10):
            self.assertEqual(self.request("GET", "/", headers=self.basic(password="wrong"), raw=True)[0], 401)
        st, headers, body = self.raw_headers("GET", "/", self.basic(password="wrong"))
        self.assertEqual(st, 429)
        self.assertEqual(headers.get("Retry-After"), str(15 * 60))
        self.assertNotIn("WWW-Authenticate", headers)
        # login over the API shares the same per-IP count
        self.assertEqual(self.authorize(password="wrong")[0], 429)

    def test_a_signed_in_browser_is_never_throttled(self):
        for _ in range(40):
            self.assertEqual(self.request("GET", "/", headers=self.basic(), raw=True)[0], 200)
        # no credentials at all (the browser's first request) is not a failure either
        for _ in range(20):
            self.assertEqual(self.request("GET", "/", raw=True)[0], 401)
        self.assertEqual(self.request("GET", "/", headers=self.basic(), raw=True)[0], 200)

    def test_api_429_carries_retry_after(self):
        for _ in range(10):
            self.authorize(password="wrong")
        _, challenge = pkce_pair()
        st, headers, _ = self.raw_headers("POST", "/auth/v1/authorize", {"Content-Type": "application/json"},
                                          json.dumps({"username": USERNAME, "password": "wrong",
                                                      "code_challenge": challenge}).encode())
        self.assertEqual(st, 429)
        self.assertEqual(headers.get("Retry-After"), str(15 * 60))


if __name__ == "__main__":
    unittest.main()
