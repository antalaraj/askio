import time
from collections import defaultdict, deque


class SlidingWindowRateLimiter:
    """
    Process-local sliding-window rate limiter with bounded IP bucket table.
    NOTE: This limits per worker process in memory; multi-worker deployments should
    account for per-process counters unless backed by a shared database/store.
    """

    def __init__(self, window_seconds: int = 60, max_requests: int = 35, max_tracked_keys: int = 10000) -> None:
        self.window_seconds = window_seconds
        self.max_requests = max_requests
        self.max_tracked_keys = max_tracked_keys
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def is_limited(self, key: str) -> bool:
        now = time.time()
        if key not in self._buckets and len(self._buckets) >= self.max_tracked_keys:
            stale = [k for k, dq in self._buckets.items() if not dq or now - dq[-1] > self.window_seconds]
            for k in stale:
                del self._buckets[k]
            if len(self._buckets) >= self.max_tracked_keys:
                self._buckets.clear()

        bucket = self._buckets[key]
        while bucket and now - bucket[0] > self.window_seconds:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            return True
        bucket.append(now)
        return False

    def clear(self) -> None:
        self._buckets.clear()
