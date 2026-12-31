import threading
import time
from collections import defaultdict, deque


class TooManyRequests(Exception):
    def __init__(self, message: str, seconds: float) -> None:
        super().__init__(message)
        self.seconds = max(int(seconds), 1)


class RateLimiter:
    """At most `limit` events per key in a sliding window. Kept in memory: a restart clears it."""

    def __init__(self, limit: int, window: float, message: str) -> None:
        self._limit, self._window, self._message = limit, window, message
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        with self._lock:
            events = self._recent(key)
            if len(events) >= self._limit:
                raise TooManyRequests(self._message, events[0] + self._window - time.monotonic())

    def record(self, key: str) -> None:
        with self._lock:
            self._recent(key).append(time.monotonic())

    def hit(self, key: str) -> None:
        self.check(key)
        self.record(key)

    def _recent(self, key: str) -> deque[float]:
        start = time.monotonic() - self._window
        for known in list(self._events) if len(self._events) > 5000 else [key]:
            events = self._events[known]
            while events and events[0] < start:
                events.popleft()
            if not events and known != key:
                del self._events[known]
        return self._events[key]
