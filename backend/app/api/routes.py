from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile

from app.store import repository as repo
from app.api.auth import CurrentOwner, Owner, client_address
from app.auth import guests
from app.auth.service import AuthError
from app.domain.enums import Disposition, Severity, Verdict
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
    Usage,
)
from app.ingestion.parser import MAX_BYTES, parse_contract
from app.playbook.loader import load_playbook
from app.review.export import report_to_docx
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


class RunView(Run):
    """A run, with its live position while it is queued or running."""

    done: int = 0
    total: int = 0
    queue_ahead: int = 0
    stage: str = ""
    stage_round: int = 1
    stages_done: list[str] = []
    activity: str = ""  # empty when the review is not queued or running
    waiting_seconds: int = 0
    elapsed_seconds: int = 0


class ContractSummary(Record):
    id: str
    filename: str
    uploaded_at: datetime
    reviews: int


class RunSummary(Record):
    run: Run
    filename: str
    high_risks: int
    findings: int
    escalated: int
    undecided: int


@router.get("/health")
def health(request: Request) -> dict[str, str | bool | int]:
    return {
        "status": "ok",
        "ai_configured": request.app.state.runner is not None,
        "tracing_enabled": request.app.state.tracer.enabled,
        "signup_code_required": bool(request.app.state.settings.signup_code),
        "retention_days": request.app.state.settings.retention_days,
        "guest_idle_hours": int(guests.IDLE.total_seconds() // 3600),
        "guest_max_days": guests.LONGEST.days,
    }


@router.get("/playbook")
def playbook(_: CurrentOwner) -> Playbook:
    return load_playbook()


def _check_room(store: Store, owner: Owner) -> None:
    if owner.guest and store.get("guests", owner.guest.id) is None:
        raise AuthError("This session has ended. Start a new one to continue.")
    if owner.guest and len(store.where("contracts", owner_id=owner.id)) >= guests.MAX_CONTRACTS:
        raise HTTPException(
            409, f"You can keep {guests.MAX_CONTRACTS} contracts at a time. Delete one first."
        )


def _save(request: Request, store: Store, owner: Owner, name: str, data: bytes) -> ContractDocument:
    state = request.app.state
    _check_room(store, owner)
    if owner.guest:
        state.guest_limits.upload(owner.id, client_address(request))
    else:
        state.upload_limit.hit(owner.id)
    contract = parse_contract(name, data).model_copy(update={"owner_id": owner.id})
    repo.purge(store, state.settings.retention_days)
    with store.transaction():  # reading takes a while, and the session can end meanwhile
        _check_room(store, owner)
        repo.save_contract(store, contract)
    return contract


@router.post("/contracts", status_code=201)
def upload_contract(
    file: UploadFile, request: Request, store: SessionStore, owner: CurrentOwner
) -> ContractDocument:
    name = Path(file.filename or "").name[-200:]
    return _save(request, store, owner, name, file.file.read(MAX_BYTES + 1))


@router.post("/contracts/sample", status_code=201)
def sample_contract(request: Request, store: SessionStore, owner: CurrentOwner) -> ContractDocument:
    return _save(request, store, owner, SAMPLE.name, SAMPLE.read_bytes())


@router.get("/contracts")
def contracts(store: SessionStore, owner: CurrentOwner) -> list[ContractSummary]:
    """Every stored contract, so that an upload that was never reviewed can still be deleted."""
    return [
        ContractSummary(
            id=c.id,
            filename=c.filename,
            uploaded_at=c.uploaded_at,
            reviews=len(store.where("runs", contract_id=c.id)),
        )
        for c in store.where("contracts", owner_id=owner.id)[::-1]
    ]


@router.get("/contracts/{contract_id}")
def contract(contract_id: str, store: SessionStore, owner: CurrentOwner) -> ContractDocument:
    return repo.own_contract(store, owner.id, contract_id)


@router.delete("/contracts/{contract_id}", status_code=204)
def delete_contract(contract_id: str, store: SessionStore, owner: CurrentOwner) -> None:
    """Delete a contract with its reviews, findings, decisions and audit trail."""
    repo.own_contract(store, owner.id, contract_id)
    repo.delete_contract(store, contract_id)


@router.post("/contracts/{contract_id}/runs", status_code=202)
def start_run(contract_id: str, request: Request, store: SessionStore, owner: CurrentOwner) -> Run:
    state = request.app.state
    repo.own_contract(store, owner.id, contract_id)
    if state.runner is None:
        raise HTTPException(503, "Reviews need a Groq API key. Set GROQ_API_KEY and restart.")
    now = datetime.now(UTC)
    if blocked := state.runner.quota_block():
        wait = str(max(int((blocked.retry_at - now).total_seconds()), 1))
        raise HTTPException(429, str(blocked), headers={"Retry-After": wait})
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    run = Run(contract_id=contract_id, playbook_version=load_playbook().version)
    with store.transaction():  # two requests at once must not both take the last review
        repo.own_contract(store, owner.id, contract_id)  # it can have been deleted since
        last = repo.last_run(store, contract_id)
        if last and repo.is_active(last):
            raise HTTPException(409, "A review of this contract is already running.")
        if owner.guest and repo.has_active_run(store, owner.id):
            raise HTTPException(
                409, "You already have a review running. Wait until it finishes, or stop it first."
            )
        # A review the user stopped was counted when it first started.
        if not (last and last.error_code == "cancelled"):
            if owner.guest:
                own = state.settings.guest_runs_per_day
                if guests.count_runs_since(store, owner.guest, midnight) >= own:
                    raise HTTPException(
                        429, f"You have used your {own} reviews for today. The limit resets at 00:00 UTC."
                    )
            limit = state.settings.max_runs_per_day
            if repo.count_usage_since(store, midnight) >= limit:
                raise HTTPException(
                    429,
                    f"The daily limit of {limit} reviews has been reached. It resets at 00:00 UTC.",
                )
            store.add("usage", Usage(id=run.id))
            if owner.guest:
                guests.add_run(store, owner.guest, run.id)
                state.guest_limits.review(client_address(request))
        repo.create_run(store, run)
    state.runner.submit(run.id)
    return run


@router.post("/runs/{run_id}/cancel", status_code=202)
def cancel_run(run_id: str, request: Request, store: SessionStore, owner: CurrentOwner) -> Run:
    run = repo.own_run(store, owner.id, run_id)
    runner = request.app.state.runner
    if not runner or not runner.cancel(run_id):
        raise HTTPException(409, "This review is not running.")
    return run


@router.get("/runs")
def runs(store: SessionStore, owner: CurrentOwner) -> list[RunSummary]:
    summaries = []
    for run, filename in repo.list_runs(store, owner.id):
        bundles = repo.list_bundles(store, run.id)
        open_items = [b for b in bundles if b.finding.disposition != Disposition.NO_ACTION]
        summaries.append(
            RunSummary(
                run=run,
                filename=filename,
                high_risks=sum(
                    b.finding.severity == Severity.HIGH and b.finding.verdict != Verdict.COMPLIANT
                    for b in bundles
                ),
                findings=sum(b.finding.verdict != Verdict.COMPLIANT for b in bundles),
                escalated=sum(b.finding.disposition == Disposition.ESCALATE for b in bundles),
                undecided=sum(not repo.list_decisions(store, b.finding.id) for b in open_items),
            )
        )
    return summaries


@router.get("/runs/{run_id}")
def run(run_id: str, request: Request, store: SessionStore, owner: CurrentOwner) -> RunView:
    repo.own_run(store, owner.id, run_id)
    # Progress first: if the run ends in between, its final status is still returned.
    runner = request.app.state.runner
    progress = runner.progress(run_id) if runner else None
    live = asdict(progress) if progress else {}
    return RunView(**repo.get_run(store, run_id).model_dump(), **live)


@router.get("/runs/{run_id}/findings")
def findings(run_id: str, store: SessionStore, owner: CurrentOwner) -> list[FindingView]:
    repo.own_run(store, owner.id, run_id)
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
def report(run_id: str, store: SessionStore, owner: CurrentOwner) -> RiskReport:
    repo.own_run(store, owner.id, run_id)
    return build_report(store, run_id, load_playbook())


@router.get("/runs/{run_id}/report.docx")
def report_docx(run_id: str, store: SessionStore, owner: CurrentOwner) -> Response:
    repo.own_run(store, owner.id, run_id)
    return Response(
        report_to_docx(build_report(store, run_id, load_playbook())),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": 'attachment; filename="contractiq-report.docx"'},
    )


@router.get("/runs/{run_id}/audit")
def audit(run_id: str, store: SessionStore, owner: CurrentOwner) -> list[AuditEvent]:
    repo.own_run(store, owner.id, run_id)
    return repo.list_audit(store, run_id)


@router.get("/runs/{run_id}/stages")
def stages(run_id: str, store: SessionStore, owner: CurrentOwner) -> list[StageExecution]:
    repo.own_run(store, owner.id, run_id)
    return repo.list_stages(store, run_id)


@router.post("/findings/{finding_id}/decisions", status_code=201)
def decide(
    finding_id: str, body: DecisionRequest, store: SessionStore, owner: CurrentOwner
) -> ReviewDecision:
    repo.own_finding(store, owner.id, finding_id)
    return record_decision(store, finding_id, body, owner.label)


@router.post("/runs/{run_id}/complete")
def complete(run_id: str, body: CompleteRequest, store: SessionStore, owner: CurrentOwner) -> Run:
    repo.own_run(store, owner.id, run_id)
    complete_run(store, run_id, body.reviewer)
    return repo.get_run(store, run_id)
