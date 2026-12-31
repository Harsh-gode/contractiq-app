import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import { Button, buttonClass, Loading, Notice, Spinner } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { formatDate, isRunning } from "../labels";
import type { Playbook, RunStatus, RunView } from "../types";
import { Workspace } from "./Workspace";

const POLL_MS = 1500;

export function RunPage({ playbook, reviewer }: { playbook: Playbook; reviewer: string }) {
  const { runId = "" } = useParams();
  const { data: run, error, reload, settled } = useLoad(useCallback(() => api.run(runId), [runId]));

  // Keep polling through a failed request, so a brief network drop recovers by itself.
  // The next request waits for the last one, so a slow answer is never thrown away.
  const gone = error?.status === 404;
  const polling = run !== null && isRunning(run.status) && !gone;
  useEffect(() => {
    if (!polling) return;
    const timer = setTimeout(reload, POLL_MS);
    return () => clearTimeout(timer);
  }, [polling, settled, reload]);

  if (gone && run) {
    return (
      <div className="mx-auto w-full max-w-xl px-6 py-24">
        <Notice tone="error" action={<Link to="/" className={buttonClass()}>Start again</Link>}>
          This review is no longer on the server. It may have been deleted. Upload the contract
          again.
        </Notice>
      </div>
    );
  }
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
  if (isRunning(run.status)) return <Progress run={run} lost={error !== null} />;
  return (
    <Workspace
      key={run.id}
      run={run}
      playbook={playbook}
      defaultReviewer={reviewer}
      onRunChange={reload}
    />
  );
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
    detail: "An agent judges each term against your rules. Code settles every number.",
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

function Progress({ run, lost }: { run: RunView; lost: boolean }) {
  const active = STEPS.findIndex((s) => s.status === run.status);
  const queued = run.status === "QUEUED";
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const stop = async () => {
    setStopping(true);
    setError(null);
    try {
      await api.cancelRun(run.id);
    } catch (reason) {
      setError((reason as Error).message);
      setStopping(false);
    }
  };
  return (
    <div className="mx-auto w-full max-w-xl px-6 py-16">
      <h1 className="text-xl font-semibold">Reviewing the contract</h1>
      <p className="mt-1 text-muted">
        The time depends on the contract's length and the AI service's rate limits. Keep this page
        open: the server can go to sleep when nobody is connected, and that interrupts the review.
      </p>
      {queued && (
        <p role="status" className="mt-6 flex items-center gap-2">
          <Spinner />
          {run.queue_ahead > 0
            ? `Waiting for ${run.queue_ahead} other review${run.queue_ahead > 1 ? "s" : ""} to finish.`
            : "Starting."}
        </p>
      )}
      {run.waiting_seconds > 1 && (
        <p role="status" className="mt-6 text-amber-900">
          Paused by the AI service's rate limit. It continues by itself in about{" "}
          {run.waiting_seconds} seconds.
        </p>
      )}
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
              {index === active && run.total > 1 && (
                <p className="mt-1 text-sm tabular-nums">
                  {run.done} of {run.total} done
                </p>
              )}
            </div>
          </li>
        ))}
      </ol>
      <div className="mt-8 space-y-3">
        <Button busy={stopping} onClick={stop}>
          {stopping ? "Stopping after the current step" : "Stop review"}
        </Button>
        {error && <Notice tone="error">{error}</Notice>}
      </div>
      {lost && (
        <div className="mt-8">
          <Notice tone="warning">Connection lost. Trying again.</Notice>
        </div>
      )}
    </div>
  );
}

/** Offers another attempt only when one can work, and says when. */
function FailedRun({ run }: { run: RunView }) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  const opensAt = run.retry_at ? Date.parse(run.retry_at) : 0;
  const early = run.retryable && now < opensAt;

  useEffect(() => {
    if (!early) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [early]);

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

  const setup = run.error_code === "configuration";
  const stopped = run.error_code === "cancelled";
  return (
    <div className="mx-auto w-full max-w-xl space-y-4 px-6 py-24">
      <h1 className="text-xl font-semibold">{stopped ? "Review stopped" : "This review did not finish"}</h1>
      <Notice
        tone={stopped ? "warning" : "error"}
        action={
          !setup && (
            <Button busy={busy} disabled={early} onClick={retry}>
              {run.retryable ? "Resume review" : "Review again"}
            </Button>
          )
        }
      >
        {run.error}
      </Notice>
      <p className="text-sm text-muted">
        {setup
          ? "Trying again will not help until the server's setup is corrected."
          : run.retryable
            ? `${early ? `You can resume after ${formatDate(run.retry_at!)}. ` : ""}Finished steps are kept, and resuming does not count as a new review.`
            : "Another attempt counts towards the daily review limit."}
      </p>
      {error && <Notice tone="error">{error}</Notice>}
    </div>
  );
}
