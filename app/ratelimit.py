from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class TokenBucketLimiter:
    """Per-key token bucket. In-memory / single-process only (see README)."""

    capacity: float = 60.0
    refill_per_second: float = 1.0
    _buckets: dict[str, tuple[float, float]] = field(default_factory=dict)

    def allow(self, key_id: str) -> tuple[bool, float]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        tokens, updated = self._buckets.get(key_id, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - updated) * self.refill_per_second)
        if tokens >= 1.0:
            self._buckets[key_id] = (tokens - 1.0, now)
            return True, 0.0
        self._buckets[key_id] = (tokens, now)
        retry = (1.0 - tokens) / self.refill_per_second if self.refill_per_second else 60.0
        return False, round(retry, 3)
