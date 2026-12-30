"""Langfuse tracing. Without keys every call is a no-op, and a tracing problem never stops a review.

Contract text leaves the application only if LANGFUSE_CAPTURE_CONTENT=true. Otherwise traces carry
structure, timings, token counts, models and verdicts.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.core.config import Settings

log = logging.getLogger(__name__)


class Observation:
    def __init__(self, inner: Any = None, capture_content: bool = False) -> None:
        self._inner = inner
        self._capture = capture_content

    def update(self, *, content: Any = None, **fields: Any) -> None:
        """`content` may hold contract text, so it is sent only when capture is on."""
        if self._inner is None:
            return
        if content is not None and self._capture:
            fields["output"] = content
        try:
            self._inner.update(**fields)
        except Exception:
            log.warning("Could not update a Langfuse observation", exc_info=True)


class Tracer:
    def __init__(self, client: Any = None, capture_content: bool = False) -> None:
        self._client = client
        self._capture = capture_content

    @classmethod
    def from_settings(cls, settings: Settings) -> "Tracer":
        if not (settings.langfuse_public_key and settings.langfuse_secret_key):
            return cls()
        from langfuse import Langfuse

        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            base_url=settings.langfuse_base_url,
        )
        return cls(client, settings.langfuse_capture_content)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def trace_id(self, run_id: str) -> str | None:
        return self._client.create_trace_id(seed=run_id) if self._client else None

    @contextmanager
    def observe(
        self,
        name: str,
        as_type: str = "span",
        *,
        run_id: str | None = None,
        content: Any = None,
        **fields: Any,
    ) -> Iterator[Observation]:
        if self._client is None:
            yield Observation()
            return
        if run_id:
            fields["trace_context"] = {"trace_id": self.trace_id(run_id)}
        if content is not None and self._capture:
            fields["input"] = content
        with self._client.start_as_current_observation(
            name=name, as_type=as_type, **fields
        ) as inner:
            yield Observation(inner, self._capture)

    def flush(self) -> None:
        if self._client is not None:
            try:
                self._client.flush()
            except Exception:
                log.warning("Could not flush Langfuse traces", exc_info=True)
