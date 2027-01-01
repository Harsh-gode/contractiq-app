"""The comparison of two reviews must notice everything that makes the second one worse."""

import pytest

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.core.observability import Tracer
from app.domain.models import Run
from app.ingestion.parser import parse_contract
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.store import repository as repo
from app.store.memory import Store
from tests.evals.compare_runs import compare, main
from tests.scripted_model import ScriptedLLM

TERM = {
    "clause": "c1", "start": 10, "end": 50, "topic": "INDEMNIFICATION", "rule": "P-05",
    "verdict": "NON_COMPLIANT", "severity": "HIGH", "disposition": "ESCALATE", "redlines": 1,
    "doubts": [],
}


def test_the_same_findings_are_equal_even_if_the_quote_is_cut_differently():
    assert compare([TERM], [TERM]) == ([], [])
    assert compare([TERM], [{**TERM, "start": 14}]) == ([], [])


@pytest.mark.parametrize(
    ("second", "text"),
    [
        ([], "no finding"),
        ([{**TERM, "start": 60, "end": 90}], "no finding"),
        ([{**TERM, "rule": None, "verdict": "UNMAPPED", "severity": None}], "no longer applied"),
        ([{**TERM, "verdict": "NEEDS_CLARIFICATION"}], "became"),
        ([{**TERM, "severity": "LOW"}], "severity fell"),
        ([{**TERM, "disposition": "AUTO_SUGGEST"}], "no longer goes to a person"),
        ([{**TERM, "redlines": 0}], "redline is missing"),
        ([TERM, TERM], "2 times"),
    ],
)
def test_a_loss_is_reported(second, text):
    lost, _ = compare([TERM], second)
    assert len(lost) == 1 and text in lost[0]


def test_an_improvement_is_a_change_and_not_a_loss():
    unclear = {**TERM, "verdict": "NEEDS_CLARIFICATION", "redlines": 0}
    lost, changed = compare([unclear], [TERM])
    assert lost == [] and len(changed) == 1


def test_two_saved_reviews_are_compared_without_showing_contract_text(tmp_path, capsys):
    path = tmp_path / "c.db"
    store = Store(path)
    contract = parse_contract(SAMPLE.name, SAMPLE.read_bytes())
    repo.save_contract(store, contract)

    def blind(payload, answer):
        if payload["topic"] == "INDEMNIFICATION":
            return {**answer, "rule_id": None, "verdict": "UNMAPPED"}
        return answer

    def hide(payload, answer):
        for p in answer["provisions"]:
            if p["topic"] == "INDEMNIFICATION":
                p["topic"] = "GENERAL"
        return answer

    ids = []
    for llm in (ScriptedLLM(), ScriptedLLM(), ScriptedLLM(extractor=hide, assessor=blind)):
        run = Run(contract_id=contract.id, playbook_version=load_playbook().version)
        repo.create_run(store, run)
        ReviewRunner(Settings(), store, llm, Tracer()).execute(run.id)
        ids.append(run.id)
    store.close()
    assert main(ids[0], ids[1], path) == 0
    assert main(ids[0], ids[2], path) == 1
    shown = capsys.readouterr().out
    assert "P-05 NON_COMPLIANT: the rule is no longer applied" in shown
    assert "Supplier" not in shown and "Customer" not in shown
