"""The report as a Word document. It holds the same facts as the page, and no model is called."""

import io
import re

from docx import Document
from docx.shared import Pt, RGBColor

from app.domain.enums import CheckName, Disposition, EscalationReason, Verdict
from app.review.report import ReportItem, RiskReport

VERDICTS = {
    Verdict.COMPLIANT: "Compliant",
    Verdict.NON_COMPLIANT: "Non-compliant",
    Verdict.UNMAPPED: "No playbook rule",
    Verdict.NOT_ADDRESSED: "Not in contract",
    Verdict.NEEDS_CLARIFICATION: "Needs clarification",
}
ACTIONS = {
    "APPROVE": "Accepted draft", "EDIT": "Edited wording", "REJECT": "Rejected change",
    "ACKNOWLEDGE": "Acknowledged",
}
# The same wording as frontend/src/labels.ts.
REASONS = {
    EscalationReason.QUOTE_NOT_GROUNDED: "The agent's quote could not be matched to the contract",
    EscalationReason.RULE_AMBIGUOUS: "The playbook rule itself is unclear",
    EscalationReason.PROVISION_AMBIGUOUS: "The contract wording is unclear",
    EscalationReason.ASSESSMENT_INCOMPLETE: "The assessment could not be completed",
    EscalationReason.NO_PLAYBOOK_POSITION: "No confirmed playbook rule applies",
    EscalationReason.CONTRACT_SILENT: "The contract says nothing on this rule",
    EscalationReason.POSSIBLE_RULE_MISSED: "The wording suggests a playbook rule that no agent applied",
    EscalationReason.VALIDATOR_DISAGREES: "The blind validator did not confirm the finding",
    EscalationReason.REDLINE_MISSING: "No usable replacement wording was drafted",
    EscalationReason.REDLINE_FAILS_RULE: "The draft wording did not pass validation",
    EscalationReason.MISSING_INPUT: "The draft needs a decision only a person can make",
    EscalationReason.RULE_MANDATES_ESCALATION: "The playbook requires escalation for this rule",
    EscalationReason.HIGH_SEVERITY: "High-severity rules always go to a person",
}
CHECKS = {
    CheckName.QUOTE_GROUNDED: "Evidence matches the contract",
    CheckName.RULE_RETRIEVED: "Rule reference is genuine",
    CheckName.TOPIC_MATCH: "Wording matches the rule applied",
    CheckName.ASSESSMENT_COMPLETED: "Assessment completed",
    CheckName.BLIND_VERDICT: "Blind second verdict agrees",
    CheckName.REDLINE_RULE: "Draft meets the rule",
    CheckName.REDLINE_SCOPE: "Draft changes nothing else",
    CheckName.ESCALATION_KEPT: "Mandatory escalation kept",
}
INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")  # not allowed in a Word file


def _clean(text: str) -> str:
    return INVALID.sub("", text)


def _words(value: str) -> str:
    return value.replace("_", " ").capitalize()


def report_to_docx(report: RiskReport) -> bytes:
    document = Document()
    document.core_properties.title = "Contract Risk Intelligence Report"
    document.core_properties.author = "ContractIQ"
    document.styles["Normal"].font.name = "Calibri"
    document.styles["Normal"].font.size = Pt(10.5)

    document.add_heading("Contract Risk Intelligence Report", 0)
    document.add_paragraph(
        _clean(
            f"{report.filename} | playbook {report.playbook_version} | "
            f"{report.generated_at:%d %B %Y, %H:%M} UTC"
        )
    )
    document.add_heading("Executive summary", 1)
    _field(document, "Overall risk", report.overall_risk.capitalize())
    document.add_paragraph(report.overall_reason)
    still_open = report.needing_decision - report.decided
    if still_open:
        document.add_paragraph(
            f"Draft: {still_open} of {report.needing_decision} decisions are still open."
        )
    figures = [
        ("Clauses reviewed", report.clauses_reviewed),
        ("High risks", report.high_risks),
        ("Medium risks", report.medium_risks),
        *((VERDICTS[v], report.verdict_counts.get(v, 0)) for v in Verdict),
        ("Suggested redlines", report.redlines),
        ("Decisions made", f"{report.decided} of {report.needing_decision}"),
        ("Validation checks passed", f"{report.checks_passed} of {report.checks_total}"),
    ]
    table = document.add_table(rows=0, cols=2, style="Light List Accent 1")
    for label, value in figures:
        cells = table.add_row().cells
        cells[0].text, cells[1].text = label, str(value)

    document.add_heading("Findings by playbook rule", 1)
    for rule in report.rules:
        document.add_heading(f"{rule.rule_id} {_words(rule.topic)} ({rule.severity.lower()} severity)", 2)
        document.add_paragraph(rule.text)
        if rule.clarification:
            document.add_paragraph(rule.clarification)
        for item in rule.items:
            _item(document, item)
    if report.unmapped:
        document.add_heading("Terms with no playbook rule", 1)
        for item in report.unmapped:
            document.add_heading(_words(item.topic), 2)
            _item(document, item)
    if report.not_assessed:
        document.add_heading("Text not assessed", 1)
        for text in report.not_assessed:
            document.add_paragraph(_clean(text))
    document.add_heading("Limitations", 1)
    for limitation in report.limitations:
        document.add_paragraph(limitation, style="List Bullet")

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _field(document, label: str, text: str) -> None:
    paragraph = document.add_paragraph()
    paragraph.add_run(f"{label}: ").bold = True
    paragraph.add_run(_clean(text))


def _quote(document, text: str, color: RGBColor | None = None) -> None:
    run = document.add_paragraph(style="Quote").add_run(_clean(text))
    if color:
        run.font.color.rgb = color


def _item(document, item: ReportItem) -> None:
    where = f", clause {item.clause}" if item.clause else ""
    _field(document, "Result", VERDICTS[item.verdict] + where)
    if item.evidence:
        _field(document, "Original wording", "")
        _quote(document, item.evidence)
    _field(document, "Assessment", item.summary)
    if item.uncertain:
        _field(document, "Uncertain", "; ".join(REASONS[r] for r in item.uncertain))
    if item.disposition == Disposition.ESCALATE:
        _field(document, "Escalated because", "; ".join(REASONS[r] for r in item.escalation_reasons))
    for draft in item.recommendations:
        label = "Suggested wording"
        if draft.reading_id:
            label += f" (if the rule is read as a {draft.reading_id.lower()})"
        _field(document, label, "")
        _quote(document, draft.text, RGBColor(0x1E, 0x3A, 0x5F))
    if item.checks_total:
        failed = "; ".join(dict.fromkeys(CHECKS[c] for c in item.failed_checks))
        passed = item.checks_total - len(item.failed_checks)
        result = f"{passed} of {item.checks_total} checks passed"
        _field(document, "Validation", f"{result}. Failed: {failed}" if failed else result)
    if item.decision:
        reason = f". Reason: {item.decision.reason}" if item.decision.reason else ""
        _field(
            document, "Human decision",
            f"{ACTIONS[item.decision.action]} by {item.decision.reviewer}{reason}",
        )
        for warning in item.decision.policy_warnings:
            _field(document, "Warning", warning)
        if item.decision.final_text:
            _quote(document, item.decision.final_text)
    elif item.disposition != Disposition.NO_ACTION:
        _field(document, "Human decision", "still open")

