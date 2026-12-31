"""Runs the agents on the real Groq API. This is the only proof that real answers are good.

Not collected by pytest. From the backend folder:

    python -m tests.evals.live_check --quick          one call per agent role, 5 requests
    python -m tests.evals.live_check [contract-file]  a full review, about 8 requests for the sample

A full review can take ten minutes or more on Groq's base limits.
"""

import sys
import time
from pathlib import Path

from app.agents.agents import Agents, Draft
from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.store import repository as repo
from app.store.memory import Store
from app.domain.models import Provision, Run
from app.ingestion.parser import parse_contract
from app.llm.base import LLMUnavailable
from app.llm.groq import GroqLLM
from app.pipeline.batching import make_batches
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.validation.evidence import locate_quote, sentences
from app.validation.numeric import quantities

BREACHED = {f"P-0{i}": "NON_COMPLIANT" for i in range(2, 8)}
EXPECTED = {
    "meridian": BREACHED | {"P-01": "NEEDS_CLARIFICATION", "P-03": "COMPLIANT", "P-06": "COMPLIANT"},
    "northwind": BREACHED | {"P-01": "NEEDS_CLARIFICATION"},
}


def quick(env: Settings) -> int:
    """Send one real request per agent role and check each answer.

    The judging agents get several terms in one request, as in a real review.
    """
    contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
    clause = next(c for c in contract.clauses if c.heading == "Termination for Convenience")
    terms = {  # heading: topic, rule, verdict
        "Termination for Convenience": ("TERMINATION_CONVENIENCE", "P-02", "NON_COMPLIANT"),
        "Fees and Payment": ("PAYMENT_TERMS", "P-06", "COMPLIANT"),
        "Data": ("DATA_OWNERSHIP", "P-04", "NON_COMPLIANT"),
        "Confidentiality": ("CONFIDENTIALITY", None, "UNMAPPED"),
    }
    group, right = [], {}
    for number, (heading, (topic, rule_id, verdict)) in enumerate(terms.items(), 1):
        source = next(c for c in contract.clauses if c.heading == heading)
        quote = sentences(contract, source)[0]
        group.append((f"p{number}", Provision(run_id="quick", topic=topic, evidence=quote)))
        right[f"p{number}"] = (rule_id, verdict)
    provision = group[0][1]

    def judged(answer) -> bool:
        return {i.ref: (i.rule_id, i.verdict) for i in answer.items} == right

    # Extraction gets a single clause, to stay well inside the token limit.
    small = contract.model_copy(update={"clauses": [clause]})
    rule = load_playbook().rule("P-02")
    need = {"requirement": {"rule_text": rule.text, "conditions": []}, "required_inputs": []}
    agents = Agents(GroqLLM(env, Tracer()), load_playbook())
    draft = provision.evidence.text.replace("14 days", "30 days")
    roles = {
        "extractor": (
            lambda: agents.extract("quick", small, make_batches(small, 6000)[0], []),
            lambda a: any(locate_quote(contract, clause, p.quote) for p in a.provisions),
        ),
        "assessor": (
            lambda: agents.assess("quick", contract, group),
            judged,
        ),
        "redliner": (
            lambda: agents.redline("quick", contract, [("p1", Draft(provision, need))]),
            lambda a: 30 in quantities(a.items[0].replacement_text, "notice_days"),
        ),
        "validator": (
            lambda: agents.validate("quick", contract, group),
            judged,
        ),
        "redline_validator": (
            lambda: agents.validate_redline(
                "quick", contract, [("p1", Draft(provision, need, replacement=draft))]
            ),
            lambda a: a.items[0].satisfies_rule and not a.items[0].changes_unrelated_terms,
        ),
    }
    failures = 0
    for name, (ask, expected) in roles.items():
        try:
            call = ask()
        except LLMUnavailable as exc:
            print("Stopped:", exc)
            return 1
        ok = call.result is not None and expected(call.result.parsed)
        failures += not ok
        answer = call.result.parsed.model_dump_json() if call.result else call.error
        print(f"{'PASS' if ok else 'FAIL'} {name} ({call.record.duration_ms} ms): {answer}")
    print("All five agent roles work on", env.model) if not failures else print(failures, "failed")
    return 1 if failures else 0


def main(path: Path | None) -> int:
    env = Settings.from_env()
    if not env.groq_api_key:
        print("Set GROQ_API_KEY in backend/.env first.")
        return 2
    if path is None:
        return quick(env)
    expected = next((v for k, v in EXPECTED.items() if path.name.startswith(k)), {})
    store = Store()
    contract = parse_contract(path.name, path.read_bytes())
    repo.save_contract(store, contract)
    run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
    repo.create_run(store, run)

    tracer = Tracer.from_settings(env)
    started = time.perf_counter()
    ReviewRunner(env, store, GroqLLM(env, tracer), tracer).execute(run.id)
    seconds = time.perf_counter() - started

    run = repo.get_run(store, run.id)
    if run.error:
        print("Run failed:", run.error)
        return 1
    provisions = {p.id: p for p in repo.list_provisions(store, run.id)}
    seen: dict[str, set[str]] = {}
    for bundle in repo.list_bundles(store, run.id):
        finding = bundle.finding
        provision = provisions.get(finding.provision_id)
        if finding.rule_id:
            seen.setdefault(finding.rule_id, set()).add(finding.verdict)
        print(f"\n{finding.rule_id or '-':5}{finding.verdict:21}{finding.disposition}")
        print("  reasons:", ", ".join(finding.escalation_reasons) or "none")
        print("  text:   ", provision.evidence.text if provision else "(not in contract)")
        for redline in bundle.redlines:
            print("  redline:", redline.replacement_text)
        for check in bundle.checks:
            if not check.passed:
                print(f"  FAILED {check.check} ({check.method}): {check.detail}")

    stages = repo.list_stages(store, run.id)
    tokens_in = sum(s.input_tokens or 0 for s in stages)
    tokens_out = sum(s.output_tokens or 0 for s in stages)
    print(f"\n{seconds:.0f}s, {tokens_in:,} input and {tokens_out:,} output tokens")
    wrong = {r: seen.get(r) for r, v in expected.items() if seen.get(r) != {v}}
    print("Expected verdicts:", "all matched" if not wrong else f"MISMATCH {wrong}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # model text can hold characters Windows cannot print
    argument = sys.argv[1] if len(sys.argv) > 1 else str(SAMPLE)
    sys.exit(main(None if argument == "--quick" else Path(argument)))
