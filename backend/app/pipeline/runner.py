import json
import logging
import math
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from app.agents.agents import Agents
from app.core.config import Settings
from app.core.observability import Tracer
from app.store import repository as repo
from app.domain.enums import RunStatus
from app.domain.models import StageExecution, now
from app.llm.base import LLM, CallStats, LLMUnavailable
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
    stage: str = ""  # empty until the first stage starts
    stage_round: int = 1  # 2 or more when a stage had to be repeated
    stages_done: tuple[str, ...] = ()
    activity: str = "queued"  # or processing, waiting, retrying, checking, saving
    waiting_seconds: int = 0  # until a request can be sent, while waiting or retrying
    elapsed_seconds: int = 0


# Stages that run in code, without a model.
CODE_STAGES = {"evidence_check": "checking", "finalisation": "saving"}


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
        self._workflow: ReviewWorkflow | None = None  # of the review that is running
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
            workflow = None if ahead else self._workflow
        elapsed = int((now() - repo.get_run(self._store, run_id).created_at).total_seconds())
        if workflow is None or not (stage := workflow.stage):
            return Progress(done, total, ahead, elapsed_seconds=elapsed)
        state = getattr(self._llm, "state", lambda: ("processing", 0.0))
        activity, seconds = (CODE_STAGES[stage], 0.0) if stage in CODE_STAGES else state()
        return Progress(
            done, total, ahead, stage, workflow.rounds[stage],
            tuple(name for name in list(workflow.seconds) if name != stage),
            activity, math.ceil(seconds), elapsed,
        )

    def execute(self, run_id: str) -> None:
        store = self._store
        with self._lock:
            if run_id in self._cancelled and run_id not in self._active:
                self._cancelled.discard(run_id)
                return
        started, workflow, agents = time.perf_counter(), None, None
        clock = getattr(self._llm, "clock", dict)
        before = clock()
        try:
            playbook = load_playbook()
            contract = repo.get_contract(store, repo.get_run(store, run_id).contract_id)
            if trace_id := self._tracer.trace_id(run_id):
                with store.transaction():
                    repo.add_audit(
                        store, run_id, "system", "TRACE_STARTED", run_id, {"trace_id": trace_id}
                    )
            agents = Agents(
                self._llm, playbook, SavedAnswers(store, contract.id), self._guard(run_id)
            )
            workflow = ReviewWorkflow(
                store,
                agents,
                playbook,
                self._tracer,
                self._settings.llm_concurrency,
                int(self._settings.max_completion_tokens * CHARS_PER_COMPLETION_TOKEN),
                lambda done, total: self._report(run_id, done, total),
            )
            with self._lock:
                self._workflow = workflow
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
                self._workflow = None
            self._tracer.flush()
            if workflow:
                running = time.perf_counter() - started
                spent = {name: value - before[name] for name, value in clock().items()}
                self._record_timing(run_id, workflow.seconds, running, agents.unfinished, spent)

    def _record_timing(
        self, run_id: str, seconds: dict[str, float], running: float,
        unfinished: list[CallStats], clock: dict[str, float],
    ) -> None:
        """Store and log where the time went. It must never change a review's outcome."""
        store = self._store
        try:
            run = repo.get_run(store, run_id)
            total = (now() - run.created_at).total_seconds()  # since the user pressed Start
            calls = [s for s in repo.list_stages(store, run_id) if s.actor.startswith("agent:")]

            def add_up(name: str) -> int:
                """Over every call, with the one that stopped the review, which has no record."""
                lost = sum(getattr(call, name) for call in unfinished)
                return sum(getattr(call, name) or 0 for call in calls) + lost

            reasons = Counter()
            for call in [*calls, *unfinished]:
                reasons.update(call.retry_reasons or {})
            costs = (
                "requests", "refused", "retries",
                "input_tokens", "cached_tokens", "output_tokens", "estimated_tokens",
            )
            def seconds_in(name: str) -> float:
                recorded = sum(getattr(call, f"{name}_ms") or 0 for call in calls) / 1000
                return round(recorded + sum(getattr(call, name) for call in unfinished), 3)

            # What the review really spent. The rest of it was ContractIQ's own work.
            real = {**clock, "application": running - sum(clock.values())} if clock else {}
            output = {
                "stage_seconds": {name: round(spent, 3) for name, spent in seconds.items()},
                "queued_before_start_seconds": round(max(total - running, 0), 3),
                "total_seconds": round(total, 3),
                # Added up per call. Calls overlap, so these can exceed the total; the clock cannot.
                **{
                    f"{name}_seconds": seconds_in(name)
                    for name in ("waiting", "queued", "limited", "backing_off", "answering")
                },
                "clock_seconds": {name: round(value, 3) for name, value in real.items()},
                **{name: add_up(name) for name in costs},
                "succeeded": sum(1 for c in calls if c.requests and c.status == "SUCCEEDED"),
                "retry_reasons": dict(reasons),
            }
            repo.save_stage(
                store,
                StageExecution(
                    run_id=run_id, stage="timing", actor="system", status="SUCCEEDED", input={},
                    output=output, duration_ms=round(total * 1000),
                ),
            )
            log.info("Run %s timing: %s", run_id, json.dumps(output))
        except repo.NotFoundError:
            pass  # the user deleted the contract as soon as the review ended
        except Exception as exc:  # only its type: the message can repeat a stored record
            log.error("The timing of run %s was not recorded (%s)", run_id, type(exc).__name__)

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
