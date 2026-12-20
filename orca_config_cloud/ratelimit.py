"""In-memory rate limits for sign-in and password reset (#24).

One replica, so a dict is enough; the counts reset on restart. Each Limiter is a sliding
window per key (an IP or a username). A Policy pairs a per-IP Limiter with an optional
per-account one. The server answers 429 with Retry-After while either is full.

The numbers are the ones approved in #24:
- login failures: 10 per IP per 15 min, 50 per account per hour (only failures count)
- forgot-password requests: 10 per IP per hour, 3 per account per hour
- reset POSTs: 10 per IP per 15 min
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque

MAX_KEYS = 50_000  # per Limiter: a flood of random names or IPs cannot grow it past this
MAX_KEY_LEN = 256  # a long username is cut, not stored whole


class Limiter:
    def __init__(self, limit: int, window: float, clock=time.time, max_keys: int = MAX_KEYS):
        self.limit, self.window, self.clock, self.max_keys = limit, window, clock, max_keys
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._last_sweep = clock()

    def __len__(self):
        return len(self._hits)

    def _live(self, key, now):
        q = self._hits.get(key)
        if q is None:
            return None
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            del self._hits[key]
            return None
        return q

    def retry_after(self, key: str) -> int:
        """0 if one more hit is allowed now, else whole seconds until it is."""
        key = key[:MAX_KEY_LEN]
        with self._lock:
            now = self.clock()
            q = self._live(key, now)
            if q is None or len(q) < self.limit:
                return 0
            return max(1, math.ceil(q[0] + self.window - now))

    def hit(self, key: str) -> None:
        key = key[:MAX_KEY_LEN]
        with self._lock:
            now = self.clock()
            if now - self._last_sweep >= self.window or len(self._hits) >= self.max_keys:
                self._sweep(now)
            q = self._live(key, now)
            if q is None:
                q = self._hits[key] = deque()
            q.append(now)

    def _sweep(self, now):
        self._last_sweep = now
        for key in list(self._hits):
            self._live(key, now)
        # Still full inside the window: drop the keys added longest ago (dicts keep insertion
        # order) down to 90%, so a flood does not pay for a full sweep on every hit.
        excess = len(self._hits) - (self.max_keys * 9 // 10)
        for key in list(self._hits)[:max(0, excess)]:
            del self._hits[key]


class Policy:
    """A per-IP limit and an optional per-account limit, checked together."""

    def __init__(self, per_ip: Limiter, per_account: Limiter | None = None):
        self.per_ip, self.per_account = per_ip, per_account

    def _limiters(self, ip, account):
        yield self.per_ip, ip
        if self.per_account is not None and account is not None:
            yield self.per_account, account

    def retry_after(self, ip: str, account: str | None = None) -> int:
        """0 if allowed, else the seconds to put in Retry-After. Records nothing."""
        return max(lim.retry_after(key) for lim, key in self._limiters(ip, account))

    def record(self, ip: str, account: str | None = None) -> None:
        """Count one attempt (for login: one failure) against the IP and the account."""
        for lim, key in self._limiters(ip, account):
            lim.hit(key)

    def attempt(self, ip: str, account: str | None = None) -> int:
        """For endpoints where every request counts: refuse (and record nothing) while full,
        else record the request and return 0."""
        wait = self.retry_after(ip, account)
        if not wait:
            self.record(ip, account)
        return wait


class RateLimits:
    """The server's named policies: login, forgot, reset."""

    def __init__(self, clock=time.time, max_keys: int = MAX_KEYS):
        def lim(n, window):
            return Limiter(n, window, clock=clock, max_keys=max_keys)

        self.login = Policy(lim(10, 15 * 60), lim(50, 60 * 60))
        self.forgot = Policy(lim(10, 60 * 60), lim(3, 60 * 60))
        self.reset = Policy(lim(10, 15 * 60))


def client_ip(peer: str, forwarded_for: str | None, trusted_proxies: int) -> str:
    """The address to rate-limit. With N trusted proxy hops, the client is the Nth
    X-Forwarded-For entry from the right (each proxy appends the address it saw); anything
    further left can be forged. Untrusted (0), or too few entries: the socket address."""
    if trusted_proxies <= 0 or not forwarded_for:
        return peer
    hops = [h.strip() for h in forwarded_for.split(",") if h.strip()]
    if len(hops) < trusted_proxies:
        return peer
    return hops[-trusted_proxies]
