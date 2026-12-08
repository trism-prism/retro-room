"""Per-IP token bucket for signup and login, so a public demo can't be used to guess passwords at speed.

In memory, per worker: with N workers a client gets up to N times the budget. That's an approximation on
purpose (documented in README Known limitations); argon2 already makes each guess expensive.
"""

import time

MAX_KEYS = 10_000  # drop idle buckets past this, so a flood of IPs can't grow memory without bound


class RateLimiter:
    def __init__(self, per_minute: int) -> None:
        self.capacity = float(per_minute)
        self.rate = per_minute / 60.0  # tokens per second
        self.buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, last refill)

    def check(self, key: str) -> float | None:
        """Take a token. Returns None if allowed, else the seconds until one is available."""
        now = time.monotonic()
        tokens, last = self.buckets.get(key, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate)
        if tokens < 1:
            self.buckets[key] = (tokens, now)
            return (1 - tokens) / self.rate
        self.buckets[key] = (tokens - 1, now)
        if len(self.buckets) > MAX_KEYS:
            full = [k for k, (t, ts) in self.buckets.items() if t + (now - ts) * self.rate >= self.capacity]
            for k in full:
                del self.buckets[k]
        return None
