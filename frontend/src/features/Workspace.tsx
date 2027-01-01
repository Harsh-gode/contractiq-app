import { useCallback, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Button, buttonClass, Loading, Notice, SeverityLabel, VerdictBadge } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { ACTION, pageAt, STATUS, topicLabel } from "../labels";
import type { FindingView, Playbook, Run } from "../types";
import { ContractText } from "./ContractText";
import { FindingDetail } from "./FindingDetail";

const needsDecision = (v: FindingView) =>
  v.bundle.finding.disposition !== "NO_ACTION" && v.decisions.length === 0;

/** Most serious first. Terms without a rule come last; contract order breaks ties. */
const RANK = { HIGH: 0, MEDIUM: 1, LOW: 2 };
const bySeverity = (a: FindingView, b: FindingView) => {
  // A rule may have been missed, and its severity with it, so these come first as well.
  const rank = (v: FindingView) =>
    v.bundle.finding.escalation_reasons.includes("POSSIBLE_RULE_MISSED")
      ? RANK.HIGH
      : RANK[v.bundle.finding.severity ?? "LOW"];
  return rank(a) - rank(b);
};

const topicOf = (view: FindingView, playbook: Playbook) =>
  topicLabel(
    view.provision?.topic ??
      playbook.rules.find((r) => r.id === view.bundle.finding.rule_id)?.topic ??
      "OTHER",
  );

export function Workspace({
  run,
  playbook,
  defaultReviewer,
  justFinished,
  onRunChange,
}: {
  run: Run;
  playbook: Playbook;
  defaultReviewer: string;
  justFinished: boolean;
  onRunChange: () => void;
}) {
  const { data, error, reload } = useLoad(
    useCallback(
      () => Promise.all([api.contract(run.contract_id), api.findings(run.id)]),
      [run.contract_id, run.id],
    ),
  );
  const [selected, setSelected] = useState<string | null>(null);
  const detail = useRef<HTMLElement>(null);
  const [reviewer, setReviewer] = useState(defaultReviewer);
  const [closing, setClosing] = useState(false);
  const [closeError, setCloseError] = useState<string | null>(null);

  if (!data) {
    if (!error) return <Loading label="Loading findings" />;
    return (
      <div className="mx-auto w-full max-w-xl px-6 py-24">
        <Notice tone="error" action={<Button onClick={reload}>Try again</Button>}>
          {error.message}
        </Notice>
      </div>
    );
  }

  const [contract, unsorted] = data;
  const findings = unsorted.toSorted(bySeverity);
  const open = findings.filter(needsDecision);
  const current =
    findings.find((v) => v.bundle.finding.id === selected) ?? open[0] ?? findings[0] ?? null;
  const locked = run.status === "COMPLETED";

  const select = (id: string) => {
    setSelected(id);
    // On small screens the detail sits below the contract, so bring it into view.
    if (!window.matchMedia("(min-width: 64rem)").matches) {
      requestAnimationFrame(() => detail.current?.scrollIntoView());
    }
  };

  const complete = async () => {
    setClosing(true);
    setCloseError(null);
    try {
      await api.complete(run.id, reviewer.trim());
      onRunChange();
    } catch (reason) {
      setCloseError((reason as Error).message);
    }
    setClosing(false);
  };

  const groups = [
    { title: "To decide", items: open },
    { title: "Decided", items: findings.filter((v) => v.decisions.length > 0) },
    {
      title: "No action needed",
      items: findings.filter((v) => !needsDecision(v) && v.decisions.length === 0),
    },
  ].filter((g) => g.items.length > 0);

  return (
    <div className="flex flex-1 flex-col lg:h-[calc(100dvh-3.25rem)] lg:flex-none lg:overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-line bg-white px-6 py-3">
        <div className="min-w-0">
          <h1 className="truncate font-semibold">{contract.filename}</h1>
          <p className="text-sm text-muted">
            {justFinished && !locked && (
              <span role="status" className="font-medium text-emerald-800">
                ✓ Review finished ·{" "}
              </span>
            )}
            {STATUS[run.status]}
            {!locked && ` · ${open.length} of ${findings.length} findings left to decide`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {!locked && (
            <label className="flex items-center gap-2 text-sm">
              <span className="text-muted">Reviewer</span>
              <input
                value={reviewer}
                onChange={(e) => setReviewer(e.target.value)}
                placeholder="Your name"
                className="w-40 rounded-md border border-line px-3 py-1.5"
              />
            </label>
          )}
          <Link to={`/runs/${run.id}/report`} className={buttonClass()}>
            Risk report
          </Link>
          {!locked && (
            <Button
              variant="primary"
              busy={closing}
              disabled={open.length > 0 || !reviewer.trim()}
              onClick={complete}
              title={open.length > 0 ? "Decide on every finding first" : undefined}
            >
              Complete review
            </Button>
          )}
        </div>
      </div>
      {(closeError || error) && (
        <div className="px-6 pt-3">
          <Notice tone="error">{closeError ?? error?.message}</Notice>
        </div>
      )}

      <div className="grid min-h-0 flex-1 lg:grid-cols-[17rem_minmax(0,1fr)_minmax(24rem,30rem)]">
        <nav aria-label="Findings" className="border-line bg-white lg:overflow-y-auto lg:border-r">
          {groups.map((group) => (
            <section key={group.title}>
              <h2 className="bg-canvas px-4 py-2 text-xs font-medium text-muted">
                {group.title} ({group.items.length})
              </h2>
              <ul>
                {group.items.map((view) => {
                  const { finding } = view.bundle;
                  const active = finding.id === current?.bundle.finding.id;
                  const decision = view.decisions.at(-1);
                  return (
                    <li key={finding.id} className="border-b border-line">
                      <button
                        type="button"
                        aria-current={active}
                        onClick={() => select(finding.id)}
                        className={`w-full px-4 py-3 text-left ${
                          active ? "bg-blue-50" : "hover:bg-canvas"
                        }`}
                      >
                        <span className="flex items-baseline justify-between gap-2">
                          <span className="text-sm font-medium">{topicOf(view, playbook)}</span>
                          <span className="text-xs text-muted">{finding.rule_id}</span>
                        </span>
                        <span className="mt-1.5 flex flex-wrap items-center gap-2">
                          <VerdictBadge verdict={finding.verdict} />
                          <SeverityLabel severity={finding.severity} />
                        </span>
                        {decision && (
                          <span className="mt-1.5 block text-xs text-muted">
                            {ACTION[decision.action]} by {decision.reviewer}
                          </span>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </nav>

        <ContractText
          contract={contract}
          findings={findings}
          selectedId={current?.bundle.finding.id ?? null}
          onSelect={select}
        />

        <aside
          ref={detail}
          aria-label="Selected finding"
          className="border-line bg-white lg:overflow-y-auto lg:border-l">
          {current && (
            <FindingDetail
              // A new decision or another finding starts the form afresh.
              key={`${current.bundle.finding.id}-${current.decisions.length}`}
              view={current}
              title={topicOf(current, playbook)}
              clause={
                contract.clauses.find((c) => c.id === current.provision?.evidence.clause_id) ?? null
              }
              page={
                current.provision && pageAt(contract, current.provision.evidence.start)
              }
              rule={playbook.rules.find((r) => r.id === current.bundle.finding.rule_id) ?? null}
              reviewer={reviewer}
              locked={locked}
              onDecided={() => {
                setSelected(current.bundle.finding.id);
                reload();
              }}
              onNext={
                open.some((v) => v !== current)
                  ? () => select(open.find((v) => v !== current)!.bundle.finding.id)
                  : null
              }
            />
          )}
        </aside>
      </div>
    </div>
  );
}
