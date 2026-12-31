import { useCallback, useState, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api";
import { Button, buttonClass, Loading, Notice, SeverityLabel, VerdictBadge } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { ACTION, CHECK, formatDate, REASON, topicLabel, VERDICT } from "../labels";
import type { ReportItem } from "../types";

const RISK = {
  HIGH: "border-red-700 text-red-800",
  MEDIUM: "border-amber-600 text-amber-800",
  LOW: "border-emerald-700 text-emerald-800",
};

export function ReportPage() {
  const { runId = "" } = useParams();
  const { data: report, error, reload } = useLoad(useCallback(() => api.report(runId), [runId]));

  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const download = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      const url = URL.createObjectURL(await api.reportFile(runId));
      const link = document.createElement("a");
      link.href = url;
      link.download = `${report?.filename.replace(/\.[^.]+$/, "") ?? "contract"} - risk report.docx`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (reason) {
      setSaveError((reason as Error).message);
    }
    setSaving(false);
  };

  if (!report) {
    if (!error) return <Loading label="Building the report" />;
    return (
      <div className="mx-auto w-full max-w-xl px-6 py-24">
        <Notice tone="error" action={<Button onClick={reload}>Try again</Button>}>
          {error.message}
        </Notice>
      </div>
    );
  }

  const open = report.needing_decision - report.decided;
  const priorities = report.rules
    .flatMap((rule) => rule.items.map((item) => ({ rule, item })))
    .filter(({ rule, item }) => rule.severity === "HIGH" && item.verdict !== "COMPLIANT");
  const figures: [string, string | number][] = [
    ["Clauses reviewed", report.clauses_reviewed],
    ["Policy deviations", report.verdict_counts.NON_COMPLIANT ?? 0],
    ["High risks", report.high_risks],
    ["Medium risks", report.medium_risks],
    ["Needs clarification", report.verdict_counts.NEEDS_CLARIFICATION ?? 0],
    ["No playbook rule", report.verdict_counts.UNMAPPED ?? 0],
    ["Not in contract", report.verdict_counts.NOT_ADDRESSED ?? 0],
    ["Compliant", report.verdict_counts.COMPLIANT ?? 0],
    ["Recommended redlines", report.redlines],
    ["Escalations", report.escalated],
    ["Decisions made", `${report.decided} of ${report.needing_decision}`],
  ];

  return (
    <div className="mx-auto w-full max-w-4xl px-6 py-8 print:max-w-none print:p-0">
      <div className="no-print mb-6 flex flex-wrap justify-between gap-3">
        <Link to={`/runs/${runId}`} className={buttonClass()}>
          Back to the review
        </Link>
        <div className="flex flex-wrap gap-3">
          <Button busy={saving} onClick={download}>
            Download for Word
          </Button>
          <Button variant="primary" onClick={() => window.print()}>
            Print or save as PDF
          </Button>
        </div>
      </div>
      {saveError && (
        <div className="no-print mb-6">
          <Notice tone="error">{saveError}</Notice>
        </div>
      )}

      <article className="space-y-8 rounded-lg border border-line bg-white p-8 text-sm print:border-0 print:p-0">
        <header>
          <h1 className="text-2xl font-semibold">Contract Risk Intelligence Report</h1>
          <p className="mt-1 text-muted">
            {report.filename} · playbook {report.playbook_version} · {formatDate(report.generated_at)}
          </p>
        </header>

        <h2 className="text-lg font-semibold">Executive summary</h2>
        <section className={`border-l-4 pl-4 ${RISK[report.overall_risk]}`}>
          <p className="text-xl font-semibold">
            {report.overall_risk[0] + report.overall_risk.slice(1).toLowerCase()} risk
          </p>
          <p className="mt-1 text-ink">{report.overall_reason}</p>
        </section>

        <section>
          <dl className="grid grid-cols-2 gap-y-4 sm:grid-cols-4">
            {figures.map(([label, value]) => (
              <div key={label}>
                <dt className="text-muted">{label}</dt>
                <dd className="text-xl font-semibold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          <p className="mt-4">
            {report.checks_passed} of{" "}
            {report.checks_total} validation checks passed.{" "}
            {open === 0
              ? "A reviewer has decided every finding that needed it."
              : `${open} of ${report.needing_decision} decisions are still open, so this report is a draft.`}
          </p>
        </section>

        {priorities.length > 0 && (
          <ReportSection title="Highest priority">
            <ul className="list-disc space-y-1 pl-5">
              {priorities.map(({ rule, item }) => (
                <li key={item.finding_id}>
                  <span className="font-medium">
                    {rule.rule_id} {topicLabel(rule.topic)}
                  </span>
                  : {VERDICT[item.verdict].label.toLowerCase()}
                  {item.clause && `, clause ${item.clause}`}
                  {!item.decision && ", still open"}
                </li>
              ))}
            </ul>
          </ReportSection>
        )}

        <ReportSection title="Playbook rules">
          {report.rules.map((rule) => (
            <div key={rule.rule_id} className="border-t border-line py-4">
              <div className="keep-next flex flex-wrap items-baseline gap-x-3">
                <h3 className="font-semibold">
                  {rule.rule_id} {topicLabel(rule.topic)}
                </h3>
                <SeverityLabel severity={rule.severity} />
              </div>
              <p className="keep-next mt-1 text-muted">{rule.text}</p>
              {rule.clarification && (
                <p className="keep-next mt-2 border-l-2 border-amber-500 pl-3">
                  {rule.clarification}
                </p>
              )}
              {rule.items.map((item) => (
                <Item key={item.finding_id} item={item} />
              ))}
            </div>
          ))}
        </ReportSection>

        {report.unmapped.length > 0 && (
          <ReportSection
            title="Terms with no playbook rule"
            intro="The playbook takes no position on these, so ContractIQ does not call them compliant or non-compliant."
          >
            {report.unmapped.map((item) => (
              <div key={item.finding_id} className="border-t border-line py-4">
                <h3 className="font-semibold">{topicLabel(item.topic)}</h3>
                <Item item={item} />
              </div>
            ))}
          </ReportSection>
        )}

        {report.not_assessed.length > 0 && (
          <ReportSection title="Text not assessed" intro="The title and opening text before the first clause.">
            {report.not_assessed.map((text) => (
              <p key={text} className="whitespace-pre-wrap border-t border-line py-4 font-contract">
                {text}
              </p>
            ))}
          </ReportSection>
        )}

        <ReportSection title="Limitations">
          <ul className="list-disc space-y-1 pl-5">
            {report.limitations.map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
        </ReportSection>
      </article>
    </div>
  );
}

function ReportSection({
  title,
  intro,
  children,
}: {
  title: string;
  intro?: string;
  children: ReactNode;
}) {
  return (
    <section>
      <h2 className="text-lg font-semibold">{title}</h2>
      {intro && <p className="keep-next mt-1 text-muted">{intro}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

function validatorResult({ checks_total, failed_checks }: ReportItem): string {
  if (checks_total === 0) return "not run.";
  if (failed_checks.length === 0) return `all ${checks_total} checks passed.`;
  const names = failed_checks.map((c) => CHECK[c] ?? c).join("; ");
  return `${failed_checks.length} of ${checks_total} checks failed: ${names}.`;
}

function Item({ item }: { item: ReportItem }) {
  const { decision } = item;
  return (
    <div className="mt-3 break-inside-avoid space-y-2">
      <p className="flex flex-wrap items-center gap-3">
        <VerdictBadge verdict={item.verdict} />
        {item.clause && <span className="text-muted">Clause {item.clause}</span>}
      </p>
      {item.evidence && (
        <blockquote className="border-l-2 border-line pl-3 font-contract leading-6">
          {item.evidence}
        </blockquote>
      )}
      <p>{item.summary}</p>
      {item.uncertain.length > 0 && <p className="font-medium text-amber-900">Uncertain result</p>}
      {item.escalation_reasons.length > 0 && (
        <p>
          <span className="font-medium">Escalated because: </span>
          {item.escalation_reasons.map((r) => REASON[r] ?? r).join("; ")}.
        </p>
      )}
      {item.recommendations.map((r) => (
        <div key={r.text}>
          <p className="font-medium">
            AI recommendation
            {r.reading_id && `, if the cap must be ${r.reading_id === "FLOOR" ? "at least" : "at most"} 12 months`}
          </p>
          <p className="mt-1 border-l-2 border-navy pl-3 font-contract leading-6">{r.text}</p>
        </div>
      ))}
      <p>
        <span className="font-medium">Validator result: </span>
        {validatorResult(item)}
      </p>
      {decision ? (
        <div>
          <p>
            <span className="font-medium">Human decision: </span>
            {ACTION[decision.action]} by {decision.reviewer}, {formatDate(decision.decided_at)}
            {decision.reason && `. Reason: ${decision.reason}`}
          </p>
          {decision.policy_warnings.map((warning) => (
            <p key={warning} className="mt-1 font-medium text-amber-900">
              Warning: {warning}
            </p>
          ))}
          {decision.final_text && (
            <p className="mt-1 border-l-2 border-emerald-600 pl-3 font-contract leading-6">
              {decision.final_text}
            </p>
          )}
        </div>
      ) : (
        <p>
          <span className="font-medium">Human decision: </span>
          {item.disposition === "NO_ACTION" ? "not needed, the term meets the rule." : "still open."}
        </p>
      )}
    </div>
  );
}
