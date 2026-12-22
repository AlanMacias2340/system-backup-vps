from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from . import config


@dataclass
class _Bucket:
    failures: deque[float] = field(default_factory=deque)
    blocked_until: float = 0.0
    touched_at: float = 0.0


class LoginThrottle:
    """Small per-process login limiter; it never trusts forwarded headers."""

    def __init__(self, max_buckets: int = 4096) -> None:
        self._max_buckets = max_buckets
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                return 0
            bucket.touched_at = now
            self._buckets.move_to_end(key)
            if bucket.blocked_until > now:
                return max(1, math.ceil(bucket.blocked_until - now))
            self._prune_failures(bucket, now)
            if not bucket.failures:
                self._buckets.pop(key, None)
            return 0

    def record_failure(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            bucket = self._get_bucket(key, now)
            self._prune_failures(bucket, now)
            bucket.failures.append(now)
            bucket.touched_at = now
            self._buckets.move_to_end(key)
            if len(bucket.failures) >= config.LOGIN_RATE_LIMIT_ATTEMPTS:
                bucket.failures.clear()
                bucket.blocked_until = now + config.LOGIN_RATE_LIMIT_COOLDOWN_SECONDS
                return config.LOGIN_RATE_LIMIT_COOLDOWN_SECONDS
            return 0

    def record_success(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def _get_bucket(self, key: str, now: float) -> _Bucket:
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self._max_buckets:
                self._buckets.popitem(last=False)
            bucket = _Bucket(touched_at=now)
            self._buckets[key] = bucket
        return bucket

    @staticmethod
    def _prune_failures(bucket: _Bucket, now: float) -> None:
        cutoff = now - config.LOGIN_RATE_LIMIT_WINDOW_SECONDS
        while bucket.failures and bucket.failures[0] <= cutoff:
            bucket.failures.popleft()


login_throttle = LoginThrottle()
