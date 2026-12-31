import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from app.agents.agents import Agents
from app.core.config import Settings
from app.core.observability import Tracer
from app.store import repository as repo
from app.domain.enums import RunStatus
from app.llm.base import LLM, LLMUnavailable
from app.pipeline.batching import CHARS_PER_COMPLETION_TOKEN
from app.pipeline.saved import SavedAnswers
from app.pipeline.workflow import ReviewWorkflow, WorkflowError
from app.store.memory import Store
from app.playbook.loader import load_playbook

log = logging.getLogger(__name__)
# Failures that still use up one of the day's reviews. The rest are nobody's fault.
STOPPED = "You stopped this review. Finished steps were kept."
COUNTED = {"cancelled", "review_failed", "internal"}


@dataclass(frozen=True)
class Progress:
    """Where a running review stands. Not stored: it means nothing once the review ends."""

    done: int = 0
    total: int = 0
    queue_ahead: int = 0
    waiting_seconds: int = 0


class ReviewRunner:
    """Runs reviews in the background, one at a time."""

    def __init__(self, settings: Settings, store: Store, llm: LLM, tracer: Tracer) -> None:
        self._settings = settings
        self._store = store
        self._llm = llm
        self._tracer = tracer
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review")
        self._lock = threading.Lock()
        self._active: OrderedDict[str, tuple[int, int]] = OrderedDict()  # run ID to steps done, total
        self._cancelled: set[str] = set()
        self._closing = False

    def submit(self, run_id: str) -> None:
        with self._lock:
            self._active[run_id] = (0, 0)
        self._pool.submit(self.execute, run_id)

    def cancel(self, run_id: str) -> bool:
        """Stop a review before its next request, or at once if it is still waiting for its turn.
        False if it is not queued or running."""
        with self._lock:
            if run_id not in self._active:
                return False
            self._cancelled.add(run_id)
            waiting = next(iter(self._active)) != run_id
            if waiting:
                del self._active[run_id]
        if waiting:
            self._fail(self._store, run_id, STOPPED, error_code="cancelled", retryable=True)
        return True

    def close(self) -> None:
        self._closing = True
        if close := getattr(self._llm, "close", None):
            close()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._tracer.flush()

    def quota_block(self) -> LLMUnavailable | None:
        """Set while the provider's daily limit makes any new review pointless."""
        check = getattr(self._llm, "quota_block", None)
        return check() if check else None

    def progress(self, run_id: str) -> Progress | None:
        with self._lock:
            if run_id not in self._active:
                return None
            ahead = list(self._active).index(run_id)
            done, total = self._active[run_id]
        waiting = getattr(self._llm, "waiting_seconds", None)
        seconds = round(waiting()) if waiting and not ahead else 0
        return Progress(done, total, ahead, seconds)

    def execute(self, run_id: str) -> None:
        store = self._store
        with self._lock:
            if run_id in self._cancelled and run_id not in self._active:
                self._cancelled.discard(run_id)
                return
        try:
            playbook = load_playbook()
            contract = repo.get_contract(store, repo.get_run(store, run_id).contract_id)
            if trace_id := self._tracer.trace_id(run_id):
                with store.transaction():
                    repo.add_audit(
                        store, run_id, "system", "TRACE_STARTED", run_id, {"trace_id": trace_id}
                    )
            workflow = ReviewWorkflow(
                store,
                Agents(self._llm, playbook, SavedAnswers(store, contract.id), self._guard(run_id)),
                playbook,
                self._tracer,
                self._settings.llm_concurrency,
                int(self._settings.max_completion_tokens * CHARS_PER_COMPLETION_TOKEN),
                lambda done, total: self._report(run_id, done, total),
            )
            workflow.run(run_id, contract)
            repo.remove_answers(store, contract.id)
        except LLMUnavailable as exc:
            log.error("Run %s stopped: %s", run_id, exc)
            self._fail(
                store, run_id, str(exc), error_code=exc.code, retryable=exc.retryable,
                retry_at=exc.retry_at,
            )
        except WorkflowError as exc:
            log.error("Run %s stopped: %s", run_id, exc)
            self._fail(store, run_id, str(exc), error_code="review_failed")
        except Exception:
            log.exception("Run %s failed unexpectedly", run_id)
            message = "The review stopped because of an internal error."
            self._fail(store, run_id, message, error_code="internal")
        finally:
            with self._lock:
                self._active.pop(run_id, None)
                self._cancelled.discard(run_id)
            self._tracer.flush()

    def _report(self, run_id: str, done: int, total: int) -> None:
        with self._lock:
            if run_id in self._active:
                self._active[run_id] = (done, total)

    def _guard(self, run_id: str):
        """Stops a review that was cancelled, or that would hold up every other one for too long."""
        minutes = self._settings.review_minutes
        deadline = time.monotonic() + minutes * 60

        def check() -> None:
            if self._closing:
                raise LLMUnavailable(repo.CUT_OFF, "interrupted")
            if run_id in self._cancelled:
                raise LLMUnavailable(STOPPED, "cancelled")
            if time.monotonic() > deadline:
                raise LLMUnavailable(
                    f"The review reached its {minutes}-minute limit. Finished steps are kept, so "
                    "resuming carries on from here.",
                    "deadline",
                )

        return check

    @staticmethod
    def _fail(store: Store, run_id: str, message: str, **failure) -> None:
        with store.transaction():
            repo.set_status(store, run_id, RunStatus.FAILED, error=message, **failure)
            if failure["error_code"] not in COUNTED:
                store.remove("usage", [run_id])
