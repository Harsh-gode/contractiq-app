import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import { Button, Loading, Notice, Spinner } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { isRunning } from "../labels";
import type { Playbook, Run, RunStatus } from "../types";
import { Workspace } from "./Workspace";

const POLL_MS = 1500;

export function RunPage({ playbook }: { playbook: Playbook }) {
  const { runId = "" } = useParams();
  const { data: run, error, reload } = useLoad(useCallback(() => api.run(runId), [runId]));

  // Keep polling through a failed request, so a brief network drop recovers by itself.
  useEffect(() => {
    if (!run || !isRunning(run.status)) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [run, reload]);

  if (error && !run) {
    return (
      <div className="mx-auto w-full max-w-xl px-6 py-24">
        <Notice tone="error" action={<Button onClick={reload}>Try again</Button>}>
          {error.message}
        </Notice>
      </div>
    );
  }
  if (!run || run.id !== runId) return <Loading label="Loading review" />;
  if (run.status === "FAILED") return <FailedRun run={run} />;
  if (isRunning(run.status)) return <Progress status={run.status} lost={error !== null} />;
  return <Workspace key={run.id} run={run} playbook={playbook} onRunChange={reload} />;
}

const STEPS: { status: RunStatus; title: string; detail: string }[] = [
  {
    status: "EXTRACTING",
    title: "Extract clauses",
    detail: "An agent splits the contract into terms. Code matches every quote to the original.",
  },
  {
    status: "ASSESSING",
    title: "Assess against the playbook",
    detail: "An agent looks up the rule for each term. Code settles every number.",
  },
  {
    status: "REDLINING",
    title: "Draft replacement wording",
    detail: "An agent drafts new wording for each deviation.",
  },
  {
    status: "VALIDATING",
    title: "Validate with a blind second check",
    detail: "A second agent judges each term without seeing the first verdict, then checks drafts.",
  },
];

function Progress({ status, lost }: { status: RunStatus; lost: boolean }) {
  const active = STEPS.findIndex((s) => s.status === status);
  return (
    <div className="mx-auto w-full max-w-xl px-6 py-16">
      <h1 className="text-xl font-semibold">Reviewing the contract</h1>
      <p className="mt-1 text-muted">
        This can take ten minutes or more, depending on the AI service's rate limits. You can leave this page and come back.
      </p>
      <ol className="mt-8 space-y-6" aria-live="polite">
        {STEPS.map((step, index) => (
          <li key={step.status} className="flex gap-4">
            <span
              className={`flex size-7 shrink-0 items-center justify-center rounded-full border text-sm ${
                index < active
                  ? "border-navy bg-navy text-white"
                  : index === active
                    ? "border-navy text-navy"
                    : "border-line text-muted"
              }`}
            >
              {index < active ? "✓" : index === active ? <Spinner /> : index + 1}
            </span>
            <div className={index > active ? "text-muted" : ""}>
              <p className="font-medium">{step.title}</p>
              <p className="text-sm text-muted">{step.detail}</p>
            </div>
          </li>
        ))}
      </ol>
      {lost && (
        <div className="mt-8">
          <Notice tone="warning">Connection lost. Trying again.</Notice>
        </div>
      )}
    </div>
  );
}

function FailedRun({ run }: { run: Run }) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const retry = async () => {
    setBusy(true);
    setError(null);
    try {
      navigate(`/runs/${(await api.startRun(run.contract_id)).id}`);
    } catch (reason) {
      setError((reason as Error).message);
    }
    setBusy(false);
  };
  return (
    <div className="mx-auto w-full max-w-xl space-y-4 px-6 py-24">
      <h1 className="text-xl font-semibold">This review did not finish</h1>
      <Notice
        tone="error"
        action={
          <Button busy={busy} onClick={retry}>
            Review again
          </Button>
        }
      >
        {run.error}
      </Notice>
      {error && <Notice tone="error">{error}</Notice>}
    </div>
  );
}
