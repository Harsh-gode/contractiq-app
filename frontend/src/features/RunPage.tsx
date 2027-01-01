import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import { Button, buttonClass, Loading, Notice, Spinner } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { formatDate, isRunning } from "../labels";
import type { Playbook, RunView, Stage } from "../types";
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

  // True only if this page saw the review running, so an old review is not announced as new.
  const [seen, setSeen] = useState("");
  useEffect(() => {
    if (polling) setSeen(runId);
  }, [polling, runId]);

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
      justFinished={seen === run.id}
      onRunChange={reload}
    />
  );
}

const STEPS: { stage: Stage; title: string; agent: string; detail: string }[] = [
  {
    stage: "extraction",
    title: "Extract clauses",
    agent: "The extraction agent",
    detail: "An agent splits the contract into terms.",
  },
  {
    stage: "evidence_check",
    title: "Check the evidence",
    agent: "ContractIQ",
    detail: "Code matches every quote to the contract and looks for skipped sentences.",
  },
  {
    stage: "assessment",
    title: "Assess against the playbook",
    agent: "The assessment agent",
    detail: "An agent judges each term against your rules. Code settles every number.",
  },
  {
    stage: "redline",
    title: "Draft replacement wording",
    agent: "The redlining agent",
    detail: "An agent drafts new wording for each deviation.",
  },
  {
    stage: "second_check",
    title: "Blind second check",
    agent: "The independent validation agent",
    detail: "A second agent judges each term without seeing the first verdict.",
  },
  {
    stage: "redline_check",
    title: "Check the drafts",
    agent: "The redline validation agent",
    detail: "Another agent and code test each draft against its rule.",
  },
  {
    stage: "finalisation",
    title: "Save the results",
    agent: "ContractIQ",
    detail: "Findings, evidence and checks are stored together.",
  },
];

/** What is happening, from the server's own account of it. */
function describe(run: RunView, wait: number): { title: string; text: string; paused: boolean } {
  const agent = STEPS.find((s) => s.stage === run.stage)?.agent ?? "The review";
  const when = wait > 0 ? `in about ${duration(wait)}` : "any moment now";
  switch (run.activity) {
    case "queued":
      return {
        title: run.queue_ahead > 0 ? "Waiting for its turn" : "Starting",
        text:
          run.queue_ahead > 0
            ? `${run.queue_ahead} other review${run.queue_ahead > 1 ? "s" : ""} will finish first.`
            : "The review is about to begin.",
        paused: run.queue_ahead > 0,
      };
    case "waiting":
      return {
        title: "Waiting for AI capacity",
        text:
          "Your contract is safe. We're waiting for AI processing capacity and will resume " +
          `automatically ${when}.`,
        paused: true,
      };
    case "retrying":
      return wait > 0
        ? {
            title: "Trying again shortly",
            text: `The AI service had a problem. ${agent}'s request is sent again ${when}.`,
            paused: true,
          }
        : {
            title: "Trying again",
            text: `${agent}'s request was sent again. Waiting for the answer.`,
            paused: false,
          };
    case "checking":
      return { title: "Validating evidence", text: "Comparing every quote with the contract.", paused: false };
    case "saving":
      return { title: "Saving results", text: "Storing the findings.", paused: false };
    default:
      return { title: "Processing", text: `${agent} is working.`, paused: false };
  }
}

const ROUNDS: Partial<Record<Stage, string>> = {
  extraction: "Reading again, because some quotes did not match or a sentence was missed.",
  evidence_check: "Checking the second reading.",
  redline: "Drafting again, because a check rejected some wording.",
  redline_check: "Checking the new drafts.",
};

const duration = (seconds: number) =>
  seconds < 60
    ? `${seconds} second${seconds === 1 ? "" : "s"}`
    : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;

/** Whole seconds since `mark` last changed, so times keep moving between two answers. */
function useSecondsSince(mark: unknown): number {
  const [start, setStart] = useState(Date.now);
  const [now, setNow] = useState(start);
  useEffect(() => {
    setStart(Date.now());
    setNow(Date.now());
  }, [mark]);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(timer);
  }, []);
  return Math.max(0, Math.floor((now - start) / 1000));
}

function Progress({ run, lost }: { run: RunView; lost: boolean }) {
  const active = STEPS.findIndex((s) => s.stage === run.stage);
  const age = useSecondsSince(run);
  const wait = Math.max(0, run.waiting_seconds - age);
  const { title, text, paused } = describe(run, wait);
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
    <div className="mx-auto w-full max-w-xl px-6 py-12">
      <h1 className="text-xl font-semibold">Reviewing the contract</h1>
      <p className="mt-1 text-muted">
        The time depends on the contract's length and the AI service's rate limits. Keep this page
        open: the server can go to sleep when nobody is connected, and that interrupts the review.
      </p>

      <section
        aria-label="Current activity"
        className={`mt-6 overflow-hidden rounded-md border ${
          paused || lost ? "border-amber-300 bg-amber-50" : "border-line bg-white"
        }`}
      >
        <div className="px-4 py-3">
          <div className="flex items-baseline justify-between gap-4">
            {/* Only the title is announced. A countdown would interrupt a screen reader. */}
            <p role="status" className="font-medium">
              {lost ? "Connection lost. Trying again." : title}
            </p>
            {!lost && (
              <p className="shrink-0 text-sm tabular-nums text-muted">
                {duration(run.elapsed_seconds + age)}
              </p>
            )}
          </div>
          <p className="mt-0.5 text-sm tabular-nums">
            {lost
              ? "The review runs on the server, so it does not depend on this connection. The steps below may be out of date."
              : text}
          </p>
        </div>
        <div aria-hidden className="h-1 bg-line">
          {!lost &&
            (paused ? (
              <div className="h-full animate-pulse bg-amber-500 motion-reduce:animate-none" />
            ) : (
              <div className="h-full w-1/3 animate-[sweep_1.8s_ease-in-out_infinite] bg-navy motion-reduce:w-full motion-reduce:animate-none" />
            ))}
        </div>
      </section>

      <ol className="mt-8 space-y-5">
        {STEPS.map((step, index) => {
          const current = index === active;
          const done = index < active && run.stages_done.includes(step.stage);
          // Without a deviation there is no wording to draft.
          const skipped = index < active && !done;
          return (
            <li key={step.stage} aria-current={current ? "step" : undefined} className="flex gap-4">
              <span
                className={`flex size-7 shrink-0 items-center justify-center rounded-full border text-sm ${
                  done
                    ? "border-navy bg-navy text-white"
                    : current
                      ? "border-navy text-navy"
                      : "border-line text-muted"
                }`}
              >
                {done ? "✓" : skipped ? "–" : current && !paused && !lost ? <Spinner /> : index + 1}
              </span>
              <div className={index > active || skipped ? "text-muted" : ""}>
                <p className="font-medium">
                  {step.title}
                  {done && <span className="sr-only"> (done)</span>}
                </p>
                <p className="text-sm text-muted">{skipped ? "Not needed." : step.detail}</p>
                {current && run.stage_round > 1 && ROUNDS[step.stage] && (
                  <p className="mt-1 text-sm">{ROUNDS[step.stage]}</p>
                )}
                {current && run.total > 1 && (
                  <p className="mt-1 text-sm tabular-nums">
                    {run.done} of {run.total} requests done
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      <div className="mt-8 space-y-3">
        <Button busy={stopping} onClick={stop}>
          {stopping ? "Stopping after the current step" : "Stop review"}
        </Button>
        {error && <Notice tone="error">{error}</Notice>}
      </div>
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
