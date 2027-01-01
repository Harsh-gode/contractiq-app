"""Decides when a request may be sent, so that requests wait for room instead of being refused.

Groq refills its tokens-per-minute allowance steadily. Requests queue here in order. Only the first
one watches the allowance, so threads never wake together and refuse each other. What is left is
known from Groq's own headers and answers. Until Groq has stated a limit, nothing is held back.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

MINUTE = 60.0


@dataclass
class _Sending:
    tokens: float
    again: bool


class Pacer:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._queue: dict[int, float] = {}  # waiting tickets and the tokens each one needs
        self._sending: dict[int, _Sending] = {}
        self._tickets = 0
        self._paused_until = 0.0
        self._backing_off: dict[int, float] = {}  # ticket to the time its next try is due
        self._limit: float | None = None  # tokens a minute
        self._left = 0.0  # tokens left at `_as_of`
        self._as_of = 0.0
        self._closed = False
        self._clock = {"answering": 0.0, "waiting": 0.0}  # real seconds, not added up per request
        self._ticked = time.monotonic()

    def clock(self) -> dict[str, float]:
        """Seconds so far with a request at Groq, and with every request held back. Requests side
        by side count once, so these can be compared with the length of a review."""
        with self._changed:
            self._tick()
            return dict(self._clock)

    def _tick(self) -> None:
        """Add the time since the last change to what was going on. Call it before each change."""
        now = time.monotonic()
        if self._sending:
            self._clock["answering"] += now - self._ticked
        elif self._queue or self._backing_off:
            self._clock["waiting"] += now - self._ticked
        self._ticked = now

    def ticket(self) -> int:
        """A place in the queue. A request keeps it through its retries."""
        with self._changed:
            self._tickets += 1
            return self._tickets

    def enter(
        self, ticket: int, tokens: float, deadline: float, *, again: bool,
        too_late: Callable[[float | None], Exception], closed: Callable[[], Exception],
    ) -> None:
        """Return when this request should fit. Raise if that is after the deadline."""
        with self._changed:
            self._tick()
            self._queue[ticket] = tokens
            try:
                while True:
                    if self._closed:
                        raise closed()
                    now, delay = time.monotonic(), None
                    if min(self._queue) == ticket:
                        delay = self._delay(tokens, now)
                        if delay <= 0:
                            self._tick()
                            self._sending[ticket] = _Sending(tokens, again)
                            return
                        if now + delay > deadline:
                            raise too_late(delay)
                    elif now >= deadline:
                        raise too_late(None)
                    self._changed.wait(deadline - now if delay is None else delay)
            finally:
                self._tick()
                del self._queue[ticket]
                self._changed.notify_all()

    def answered(self, ticket: int, used: float, limit: float | None, left: float | None) -> None:
        """`used` is what the request really cost. `limit` and `left` are from Groq's headers, with
        the part of the reservation that was not used added back to `left`."""
        with self._changed:
            now = time.monotonic()
            self._tick()
            known = self._level(now) - used if self._limit else None
            self._sending.pop(ticket, None)
            if limit:
                self._limit = limit
            if self._limit:
                # Ours leaves out other programs that share the allowance. Groq's is the most that
                # can be left. The lower of the two is therefore the better one.
                figures = [f for f in (known, left) if f is not None]
                self._left, self._as_of = min(figures, default=self._limit), now
            self._changed.notify_all()

    def refused(self, ticket: int, seconds: float, tokens: float, limit: float | None) -> None:
        """Hold every request back for as long as Groq asked."""
        with self._changed:
            now = time.monotonic()
            self._tick()
            self._sending.pop(ticket, None)
            self._paused_until = max(self._paused_until, now + seconds)
            if limit:
                self._limit = limit
            if self._limit:
                # When the pause ends there is room for this request and no more.
                self._left = min(tokens, self._limit) - seconds * self._limit / MINUTE
                self._as_of = now
            self._changed.notify_all()

    def failed(self, ticket: int) -> None:
        with self._changed:
            self._tick()
            self._sending.pop(ticket, None)
            self._changed.notify_all()

    def back_off(self, ticket: int, seconds: float, closed: Callable[[], Exception]) -> None:
        """Wait before repeating one request after an outage. Others are not affected."""
        with self._changed:
            self._tick()
            until = time.monotonic() + seconds
            self._backing_off[ticket] = until
            try:
                while (left := until - time.monotonic()) > 0:
                    if self._closed:
                        raise closed()
                    self._changed.wait(left)
            finally:
                self._tick()
                del self._backing_off[ticket]

    def state(self) -> tuple[str, float]:
        """What is happening now, and for how many seconds if that is a wait.

        "waiting" only if no request is with Groq, because otherwise an agent is being answered.
        """
        with self._changed:
            now = time.monotonic()
            if self._sending:
                again = any(s.again for s in self._sending.values())
                return ("retrying" if again else "processing"), 0.0
            if self._backing_off:
                return "retrying", max(min(self._backing_off.values()) - now, 0.0)
            if self._queue:
                return "waiting", self._delay(self._queue[min(self._queue)], now)
            return "processing", 0.0

    def close(self) -> None:
        """Wake every waiting thread, so a shutdown is not held up."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()

    def _level(self, now: float) -> float:
        return min(self._limit, self._left + (now - self._as_of) * self._limit / MINUTE)

    def _delay(self, tokens: float, now: float) -> float:
        pause = self._paused_until - now
        if not self._limit:
            return max(pause, 0.0)
        room = self._level(now) - sum(s.tokens for s in self._sending.values())
        # A request larger than the allowance can only wait until the allowance is full.
        short = min(tokens, self._limit) - room
        # Under a token short is rounding, which would otherwise wake the thread over and over.
        return max(pause, short * MINUTE / self._limit if short > 1 else 0.0, 0.0)
