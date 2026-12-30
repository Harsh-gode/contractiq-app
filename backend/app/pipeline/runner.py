import logging
from concurrent.futures import ThreadPoolExecutor

from app.agents.agents import Agents
from app.core.config import Settings
from app.core.observability import Tracer
from app.store import repository as repo
from app.domain.enums import RunStatus
from app.llm.base import LLM, LLMUnavailable
from app.pipeline.workflow import ReviewWorkflow, WorkflowError
from app.store.memory import Store
from app.playbook.loader import load_playbook

log = logging.getLogger(__name__)


class ReviewRunner:
    """Runs reviews in the background, one at a time."""

    def __init__(self, settings: Settings, store: Store, llm: LLM, tracer: Tracer) -> None:
        self._settings = settings
        self._store = store
        self._llm = llm
        self._tracer = tracer
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="review")

    def submit(self, run_id: str) -> None:
        self._pool.submit(self.execute, run_id)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._tracer.flush()

    def execute(self, run_id: str) -> None:
        store = self._store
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
                Agents(self._llm, playbook),
                playbook,
                self._tracer,
                self._settings.llm_concurrency,
            )
            workflow.run(run_id, contract)
        except (LLMUnavailable, WorkflowError) as exc:
            log.error("Run %s stopped: %s", run_id, exc)
            self._fail(store, run_id, str(exc))
        except Exception:
            log.exception("Run %s failed unexpectedly", run_id)
            self._fail(store, run_id, "The review stopped because of an internal error.")
        finally:
            self._tracer.flush()

    @staticmethod
    def _fail(store: Store, run_id: str, message: str) -> None:
        with store.transaction():
            repo.set_status(store, run_id, RunStatus.FAILED, error=message)
