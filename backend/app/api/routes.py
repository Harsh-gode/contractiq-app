from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile

from app.store import repository as repo
from app.domain.enums import Disposition, Verdict
from app.domain.models import (
    AuditEvent,
    CompleteRequest,
    ContractDocument,
    DecisionRequest,
    FindingBundle,
    Playbook,
    Provision,
    Record,
    ReviewDecision,
    Run,
    StageExecution,
)
from app.ingestion.parser import MAX_BYTES, parse_contract
from app.playbook.loader import load_playbook
from app.review.report import RiskReport, build_report
from app.review.service import complete_run, record_decision
from app.store.memory import Store

SAMPLE = Path(__file__).parents[1] / "samples" / "meridian_cloud_services_agreement.txt"


def get_store(request: Request) -> Store:
    return request.app.state.store


SessionStore = Annotated[Store, Depends(get_store)]
router = APIRouter(prefix="/api")


class FindingView(Record):
    bundle: FindingBundle
    provision: Provision | None
    decisions: list[ReviewDecision]


class RunSummary(Record):
    run: Run
    filename: str
    findings: int
    escalated: int
    undecided: int


@router.get("/health")
def health(request: Request) -> dict[str, str | bool]:
    return {
        "status": "ok",
        "ai_configured": request.app.state.runner is not None,
        "tracing_enabled": request.app.state.tracer.enabled,
    }


@router.get("/playbook")
def playbook() -> Playbook:
    return load_playbook()


@router.post("/contracts", status_code=201)
def upload_contract(file: UploadFile, store: SessionStore) -> ContractDocument:
    contract = parse_contract(Path(file.filename or "").name, file.file.read(MAX_BYTES + 1))
    repo.save_contract(store, contract)
    return contract


@router.post("/contracts/sample", status_code=201)
def sample_contract(store: SessionStore) -> ContractDocument:
    contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
    repo.save_contract(store, contract)
    return contract


@router.get("/contracts/{contract_id}")
def contract(contract_id: str, store: SessionStore) -> ContractDocument:
    return repo.get_contract(store, contract_id)


@router.post("/contracts/{contract_id}/runs", status_code=202)
def start_run(contract_id: str, request: Request, store: SessionStore) -> Run:
    state = request.app.state
    repo.get_contract(store, contract_id)
    if state.runner is None:
        raise HTTPException(503, "Reviews need a Groq API key. Set GROQ_API_KEY and restart.")
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    if repo.count_runs_since(store, midnight) >= state.settings.max_runs_per_day:
        raise HTTPException(429, "The daily review limit has been reached. Try again tomorrow.")
    run = Run(contract_id=contract_id, playbook_version=load_playbook().version)
    repo.create_run(store, run)
    state.runner.submit(run.id)
    return run


@router.get("/runs")
def runs(store: SessionStore) -> list[RunSummary]:
    summaries = []
    for run, filename in repo.list_runs(store):
        bundles = repo.list_bundles(store, run.id)
        open_items = [b for b in bundles if b.finding.disposition != Disposition.NO_ACTION]
        summaries.append(
            RunSummary(
                run=run,
                filename=filename,
                findings=sum(b.finding.verdict != Verdict.COMPLIANT for b in bundles),
                escalated=sum(b.finding.disposition == Disposition.ESCALATE for b in bundles),
                undecided=sum(not repo.list_decisions(store, b.finding.id) for b in open_items),
            )
        )
    return summaries


@router.get("/runs/{run_id}")
def run(run_id: str, store: SessionStore) -> Run:
    return repo.get_run(store, run_id)


@router.get("/runs/{run_id}/findings")
def findings(run_id: str, store: SessionStore) -> list[FindingView]:
    provisions = {p.id: p for p in repo.list_provisions(store, run_id)}
    return [
        FindingView(
            bundle=b,
            provision=provisions.get(b.finding.provision_id),
            decisions=repo.list_decisions(store, b.finding.id),
        )
        for b in repo.list_bundles(store, run_id)
    ]


@router.get("/runs/{run_id}/report")
def report(run_id: str, store: SessionStore) -> RiskReport:
    return build_report(store, run_id, load_playbook())


@router.get("/runs/{run_id}/audit")
def audit(run_id: str, store: SessionStore) -> list[AuditEvent]:
    return repo.list_audit(store, run_id)


@router.get("/runs/{run_id}/stages")
def stages(run_id: str, store: SessionStore) -> list[StageExecution]:
    repo.get_run(store, run_id)
    return repo.list_stages(store, run_id)


@router.post("/findings/{finding_id}/decisions", status_code=201)
def decide(finding_id: str, body: DecisionRequest, store: SessionStore) -> ReviewDecision:
    return record_decision(store, finding_id, body)


@router.post("/runs/{run_id}/complete")
def complete(run_id: str, body: CompleteRequest, store: SessionStore) -> Run:
    complete_run(store, run_id, body.reviewer)
    return repo.get_run(store, run_id)
