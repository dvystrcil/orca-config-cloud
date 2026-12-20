"""Rate limits (#24 slice 2): in memory, per IP and per account, with Retry-After."""

import unittest

from orca_config_cloud.ratelimit import Limiter, RateLimits, client_ip
from tests.server_helpers import FakeClock


class LimiterTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.lim = Limiter(limit=10, window=900, clock=self.clock)

    def test_ten_hits_are_allowed_and_the_eleventh_is_refused(self):
        for _ in range(10):
            self.assertEqual(self.lim.retry_after("203.0.113.5"), 0)
            self.lim.hit("203.0.113.5")
        self.assertEqual(self.lim.retry_after("203.0.113.5"), 900)

    def test_retry_after_counts_down_to_when_the_oldest_hit_expires(self):
        for _ in range(10):
            self.lim.hit("203.0.113.5")
            self.clock.now += 10
        # oldest hit was 100 s ago: it leaves the window in 800 s
        self.assertEqual(self.lim.retry_after("203.0.113.5"), 800)
        self.clock.now += 800
        self.assertEqual(self.lim.retry_after("203.0.113.5"), 0)

    def test_keys_are_counted_separately(self):
        for _ in range(10):
            self.lim.hit("203.0.113.5")
        self.assertEqual(self.lim.retry_after("198.51.100.7"), 0)

    def test_expired_keys_are_pruned(self):
        for i in range(1000):
            self.lim.hit(f"user-{i}")
        self.assertEqual(len(self.lim), 1000)
        self.clock.now += 901
        self.lim.hit("someone-new")
        self.assertEqual(len(self.lim), 1)

    def test_key_count_is_capped_even_inside_the_window(self):
        lim = Limiter(limit=3, window=3600, clock=self.clock, max_keys=100)
        for i in range(500):
            lim.hit(f"random-{i}")
        self.assertLessEqual(len(lim), 100)
        self.assertEqual(lim.retry_after("random-499"), 0)  # the newest key is kept
        lim.hit("random-499")
        lim.hit("random-499")
        self.assertGreater(lim.retry_after("random-499"), 0)


class PolicyTest(unittest.TestCase):
    """The named policies the server uses, with the numbers approved in #24."""

    def setUp(self):
        self.clock = FakeClock()
        self.limits = RateLimits(clock=self.clock)

    def _fail(self, policy, n, ip, account):
        for _ in range(n):
            policy.record(ip, account)

    def test_login_ip_limit_is_10_per_15_minutes(self):
        self._fail(self.limits.login, 10, "203.0.113.5", "alice")
        self.assertGreater(self.limits.login.retry_after("203.0.113.5", "bob"), 0)
        self.clock.now += 15 * 60
        self.assertEqual(self.limits.login.retry_after("203.0.113.5", "bob"), 0)

    def test_login_account_backstop_is_50_per_hour_from_many_ips(self):
        for i in range(50):
            self.limits.login.record(f"198.51.100.{i}", "alice")
        self.assertGreater(self.limits.login.retry_after("203.0.113.99", "alice"), 0)
        self.assertEqual(self.limits.login.retry_after("203.0.113.99", "bob"), 0)
        self.clock.now += 3600
        self.assertEqual(self.limits.login.retry_after("203.0.113.99", "alice"), 0)

    def test_forgot_is_3_per_account_per_hour(self):
        for i in range(3):
            self.assertEqual(self.limits.forgot.attempt(f"198.51.100.{i}", "alice"), 0)
        self.assertGreater(self.limits.forgot.attempt("198.51.100.9", "alice"), 0)
        self.assertEqual(self.limits.forgot.attempt("198.51.100.9", "bob"), 0)

    def test_forgot_is_10_per_ip_per_hour(self):
        for i in range(10):
            self.assertEqual(self.limits.forgot.attempt("203.0.113.5", f"user-{i}"), 0)
        self.assertGreater(self.limits.forgot.attempt("203.0.113.5", "someone-else"), 0)
        self.clock.now += 3600
        self.assertEqual(self.limits.forgot.attempt("203.0.113.5", "someone-else"), 0)

    def test_a_refused_attempt_does_not_extend_the_block(self):
        for i in range(3):
            self.limits.forgot.attempt(f"198.51.100.{i}", "alice")
        for _ in range(20):
            self.limits.forgot.attempt("203.0.113.5", "alice")
        self.clock.now += 3600
        self.assertEqual(self.limits.forgot.attempt("203.0.113.6", "alice"), 0)

    def test_reset_is_10_per_ip_per_15_minutes(self):
        for _ in range(10):
            self.assertEqual(self.limits.reset.attempt("203.0.113.5"), 0)
        self.assertEqual(self.limits.reset.attempt("203.0.113.5"), 15 * 60)
        self.assertEqual(self.limits.reset.attempt("198.51.100.1"), 0)


class ClientIpTest(unittest.TestCase):
    def test_forwarded_for_is_ignored_unless_proxies_are_trusted(self):
        self.assertEqual(client_ip("198.51.100.1", "203.0.113.5", 0), "198.51.100.1")

    def test_one_trusted_hop_takes_the_rightmost_entry(self):
        self.assertEqual(client_ip("198.51.100.1", "203.0.113.66, 203.0.113.5", 1), "203.0.113.5")

    def test_two_trusted_hops_skip_the_inner_proxy(self):
        self.assertEqual(client_ip("198.51.100.1", "203.0.113.66, 203.0.113.5, 198.51.100.2", 2),
                         "203.0.113.5")

    def test_too_few_entries_falls_back_to_the_socket_address(self):
        self.assertEqual(client_ip("198.51.100.1", "203.0.113.5", 2), "198.51.100.1")
        self.assertEqual(client_ip("198.51.100.1", None, 1), "198.51.100.1")
        self.assertEqual(client_ip("198.51.100.1", " , ", 1), "198.51.100.1")


if __name__ == "__main__":
    unittest.main()
