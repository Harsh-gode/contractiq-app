"""Real Langfuse client, exporting to memory instead of the network."""

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.store import repository as repo
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.llm.groq import GroqLLM
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from tests.scripted_model import serve


@pytest.fixture
def trace_run(store):
    import threading

    server = serve(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def run_traced(capture):
        exporter = InMemorySpanExporter()
        client = Langfuse(
            public_key=f"pk-test-{capture}", secret_key="sk-test", span_exporter=exporter,
            tracer_provider=TracerProvider(),
        )
        tracer = Tracer(client, capture)
        settings = Settings(
            groq_api_key="k",
            groq_base_url=f"http://127.0.0.1:{server.server_port}",
        )
        contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
        repo.save_contract(store, contract)
        run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
        repo.create_run(store, run)
        ReviewRunner(settings, store, GroqLLM(settings, tracer), tracer).execute(run.id)
        assert repo.get_run(store, run.id).status == "AWAITING_REVIEW"
        return run, tracer, exporter.get_finished_spans()

    yield run_traced
    server.shutdown()
    server.server_close()


def test_one_trace_links_stages_agents_tools_and_generations(trace_run, store):
    run, tracer, spans = trace_run(False)
    trace_id = tracer.trace_id(run.id)
    assert {format(s.context.trace_id, "032x") for s in spans} == {trace_id}
    names = {s.name for s in spans}
    assert {"contract-review", "stage.extract", "stage.verify_evidence", "stage.assess",
            "stage.redline", "stage.validate", "stage.finalize", "assessor",
            "assessor.groq", "lookup_playbook_rules", "validator", "redline_validator"} <= names

    by_id = {s.context.span_id: s for s in spans}
    parents = {(s.name, by_id[s.parent.span_id].name) for s in spans if s.parent
               and s.parent.span_id in by_id}
    assert {("stage.assess", "contract-review"), ("assessor", "stage.assess"),
            ("assessor.groq", "assessor"), ("lookup_playbook_rules", "assessor")} <= parents
    generation = next(s for s in spans if s.name == "assessor.groq")
    assert '"input": 100' in generation.attributes["langfuse.observation.usage_details"]
    started = [e for e in repo.list_audit(store, run.id) if e.event_type == "TRACE_STARTED"]
    assert started[0].payload == {"trace_id": trace_id}


@pytest.mark.parametrize("capture", [False, True])
def test_contract_text_is_sent_only_when_allowed(trace_run, capture):
    _, _, spans = trace_run(capture)
    sent = " ".join(str(dict(s.attributes)) for s in spans)
    assert ("undisputed invoice" in sent) is capture


def test_disabled_tracer_does_nothing(tmp_path):
    tracer = Tracer.from_settings(Settings())
    with tracer.observe("x", "agent", content="secret") as span:
        span.update(content="y", level="ERROR")
    assert not tracer.enabled and tracer.trace_id("run") is None
