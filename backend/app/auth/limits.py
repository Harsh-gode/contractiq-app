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


class GuestLimits:
    """Limits on what guests can do. An address is "" when it is not known for certain, and then only
    the limits per guest and for all guests together apply. Addresses are kept in memory only."""

    def __init__(self) -> None:
        busy = "Many people are using this demo right now. Try again later."
        sessions = "Too many new sessions from your network. Try again later."
        uploads = "Too many uploads. Try again later."
        self._lock = threading.Lock()
        self.sessions = RateLimiter(10, 3600, sessions), RateLimiter(200, 3600, busy)
        self.uploads = RateLimiter(30, 3600, uploads), RateLimiter(120, 3600, busy)
        self.uploads_each = RateLimiter(15, 3600, uploads)
        self.reviews = RateLimiter(
            6, 86400, "Your network has used its reviews for today. Try again tomorrow."
        )
        self.requests = RateLimiter(300, 60, "Too many requests. Wait a moment.")

    def new_session(self, address: str) -> None:
        self._hit((self.sessions[0], address), (self.sessions[1], "all"))

    def upload(self, owner_id: str, address: str) -> None:
        self._hit(
            (self.uploads_each, owner_id), (self.uploads[0], address), (self.uploads[1], "all")
        )

    def review(self, address: str) -> None:
        self._hit((self.reviews, address))

    def _hit(self, *wanted: tuple[RateLimiter, str]) -> None:
        """Counts only if every limit allows it."""
        known = [(limiter, key) for limiter, key in wanted if key]
        with self._lock:
            for limiter, key in known:
                limiter.check(key)
            for limiter, key in known:
                limiter.record(key)
