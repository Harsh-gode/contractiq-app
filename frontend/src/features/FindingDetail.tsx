import type { ReactNode } from "react";
import { Button, Notice, SeverityLabel, VerdictBadge } from "../components/ui";
import { ACTION, CHECK, formatDate, REASON, UNCERTAIN } from "../labels";
import type { Check, Clause, Decision, FindingView, Rule } from "../types";
import { DecisionForm } from "./DecisionForm";

export function FindingDetail({
  view,
  title,
  clause,
  page,
  rule,
  reviewer,
  locked,
  onDecided,
  onNext,
}: {
  view: FindingView;
  title: string;
  clause: Clause | null;
  page: number | null;
  rule: Rule | null;
  reviewer: string;
  locked: boolean;
  onDecided: () => void;
  onNext: (() => void) | null;
}) {
  const { finding, checks } = view.bundle;
  const latest = view.decisions.at(-1);
  const doubts = finding.escalation_reasons.filter((r) => UNCERTAIN.has(r));
  const confirmed = checks.some((c) => c.check === "BLIND_VERDICT" && c.passed);
  return (
    <div className="space-y-6 px-6 py-6 text-sm">
      <header>
        <h2 className="text-lg font-semibold">{title}</h2>
        <div className="mt-2 flex flex-wrap items-center gap-3">
          <VerdictBadge verdict={finding.verdict} />
          <SeverityLabel severity={finding.severity} />
          <span className="text-xs text-muted">
            {finding.disposition === "ESCALATE"
              ? "Escalated to you"
              : finding.disposition === "AUTO_SUGGEST"
                ? "Passed every check, ready for your decision"
                : "No action needed"}
          </span>
        </div>
      </header>

      {latest && (
        <Notice
          tone="success"
          action={onNext && !locked ? <Button onClick={onNext}>Next finding</Button> : undefined}
        >
          {ACTION[latest.action]} by {latest.reviewer}
        </Notice>
      )}
      {latest?.policy_warnings.map((w) => (
        <Notice key={w} tone="warning">
          {w}
        </Notice>
      ))}

      {finding.escalation_reasons.length > 0 && (
        <Section title="Why this needs a person">
          <ul className="list-disc space-y-1 pl-5">
            {finding.escalation_reasons.map((reason) => (
              <li key={reason}>{REASON[reason] ?? reason}</li>
            ))}
          </ul>
        </Section>
      )}

      <Section title="Assessment">
        <p>{finding.explanation.summary}</p>
        {doubts.length > 0 ? (
          <p className="mt-2 border-l-2 border-amber-500 pl-3">
            <span className="font-medium">Uncertain result. </span>
            {doubts.map((r) => REASON[r]).join(". ")}.
          </p>
        ) : (
          confirmed && (
            <p className="mt-2 text-muted">
              Two agents reached this result independently. They can still both be wrong.
            </p>
          )
        )}
        {finding.explanation.severity_basis && (
          <p className="mt-2 text-muted">{finding.explanation.severity_basis}</p>
        )}
      </Section>

      {view.provision && (
        <Section
          title={[
            "Contract wording",
            clause?.number && `clause ${clause.number}`,
            page && `page ${page}`,
          ]
            .filter(Boolean)
            .join(", ")}
        >
          <blockquote className="border-l-2 border-line pl-3 font-contract leading-6">
            {view.provision.evidence.text}
          </blockquote>
        </Section>
      )}

      {rule && (
        <Section title={`Playbook rule ${rule.id}`}>
          <blockquote className="border-l-2 border-line pl-3">{rule.text}</blockquote>
          <p className="mt-2 text-muted">{rule.rationale}</p>
          {rule.clarification && (
            <div className="mt-3 rounded-md border border-amber-300 bg-amber-50 px-4 py-3">
              <p className="font-medium">This rule contradicts its own explanation</p>
              <p className="mt-1">{rule.clarification.background}</p>
              <p className="mt-3 font-medium">Questions for the rule's owner</p>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {rule.clarification.questions.map((q) => (
                  <li key={q}>{q}</li>
                ))}
              </ul>
            </div>
          )}
        </Section>
      )}

      {!locked && (
        <DecisionForm view={view} rule={rule} reviewer={reviewer} onDecided={onDecided} />
      )}
      {view.decisions.length > 0 && (
        <Section title="Decision history">
          <ol className="space-y-3">
            {view.decisions.toReversed().map((d) => (
              <DecisionEntry key={d.id} decision={d} rule={rule} />
            ))}
          </ol>
        </Section>
      )}
      {checks.length > 0 && <Checks checks={checks} />}
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h3 className="mb-2 font-semibold">{title}</h3>
      {children}
    </section>
  );
}

function DecisionEntry({ decision, rule }: { decision: Decision; rule: Rule | null }) {
  const reading = rule?.clarification?.readings.find((r) => r.id === decision.selected_reading_id);
  return (
    <li className="rounded-md border border-line px-3 py-2.5">
      <p>
        <span className="font-medium">{ACTION[decision.action]}</span> by {decision.reviewer}
        <span className="text-muted">, {formatDate(decision.decided_at)}</span>
      </p>
      {reading && <p className="mt-1">Reading applied: {reading.description}</p>}
      {decision.reason && <p className="mt-1">Reason: {decision.reason}</p>}
      {decision.final_text && (
        <p className="mt-2 whitespace-pre-wrap font-contract leading-6">{decision.final_text}</p>
      )}
    </li>
  );
}

function Checks({ checks }: { checks: Check[] }) {
  const failed = checks.filter((c) => !c.passed).length;
  return (
    <details className="rounded-md border border-line" open={failed > 0}>
      <summary className="cursor-pointer px-4 py-3 font-semibold">
        Validation: {failed === 0 ? `all ${checks.length} checks passed` : `${failed} of ${checks.length} checks failed`}
      </summary>
      <ul className="space-y-3 border-t border-line px-4 py-3">
        {checks.map((c) => (
          <li key={c.id}>
            <p className="flex justify-between gap-3">
              <span className="font-medium">{CHECK[c.check] ?? c.check}</span>
              <span className={c.passed ? "text-emerald-800" : "font-medium text-red-800"}>
                {c.passed ? "Passed" : "Failed"}
              </span>
            </p>
            <p className="text-muted">
              {c.method === "CODE" ? "Checked in code. " : "Checked by the validator agent. "}
              {c.detail}
            </p>
          </li>
        ))}
      </ul>
    </details>
  );
}
