import { useState } from "react";
import { api } from "../api";
import { Button, Notice, VerdictBadge } from "../components/ui";
import type { DecisionRequest, FindingView, Rule } from "../types";

type Mode = "APPROVE" | "EDIT" | "REJECT" | "ACKNOWLEDGE";

const SUBMIT: Record<Mode, string> = {
  APPROVE: "Accept draft",
  EDIT: "Save edited wording",
  REJECT: "Reject change",
  ACKNOWLEDGE: "Acknowledge",
};

export function DecisionForm({
  view,
  rule,
  reviewer,
  onDecided,
}: {
  view: FindingView;
  rule: Rule | null;
  reviewer: string;
  onDecided: () => void;
}) {
  const { finding, redlines, checks } = view.bundle;
  const readings = finding.reading_outcomes;
  const ambiguousRule = finding.escalation_reasons.includes("RULE_AMBIGUOUS");

  const [readingId, setReadingId] = useState<string | null>(null);
  const redline = redlines.find((r) => r.reading_id === readingId) ?? null;
  const verdict = readings.find((r) => r.reading_id === readingId)?.verdict ?? finding.verdict;
  const breached = verdict === "NON_COMPLIANT";

  const [mode, setMode] = useState<Mode | null>(null);
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const rejectedByChecks = checks.some((c) => c.redline_id === redline?.id && !c.passed);
  const canAccept = redline !== null && redline.required_inputs.length === 0 && !rejectedByChecks;
  const mustChooseReading = readings.length > 0 && readingId === null;
  const reasonRequired = ambiguousRule || mode === "EDIT" || mode === "REJECT";
  const modes: Mode[] = breached
    ? [...(redline ? (["APPROVE"] as const) : []), "EDIT", "REJECT"]
    : ["ACKNOWLEDGE", "EDIT"];

  const chooseMode = (next: Mode) => {
    setMode(next);
    setError(null);
    if (next === "EDIT") setText(redline?.replacement_text ?? view.provision?.evidence.text ?? "");
  };

  const chooseReading = (id: string) => {
    setReadingId(id);
    setMode(null);
    setError(null);
  };

  let blocker: string | null = null;
  if (!reviewer.trim()) blocker = "Enter your name in the Reviewer box at the top first.";
  else if (reasonRequired && !reason.trim()) blocker = "Add a reason to continue.";
  else if (mode === "EDIT" && !text.trim()) blocker = "Enter the wording to use.";
  else if (mode === "EDIT" && text.includes("{{"))
    blocker = "Replace the text in double braces to continue.";

  const submit = async () => {
    if (!mode) return;
    const body: DecisionRequest = { reviewer: reviewer.trim(), action: mode };
    if (reason.trim()) body.reason = reason.trim();
    if (readingId) body.selected_reading_id = readingId;
    if (mode === "APPROVE" && redline) body.redline_id = redline.id;
    if (mode === "EDIT") body.final_text = text.trim();
    setBusy(true);
    setError(null);
    try {
      await api.decide(finding.id, body);
      onDecided();
    } catch (failure) {
      setError((failure as Error).message);
      setBusy(false);
    }
  };

  return (
    <section className="space-y-4 rounded-lg border border-line bg-canvas p-4">
      <h3 className="font-semibold">
        {view.decisions.length > 0 ? "Change your decision" : "Your decision"}
      </h3>

      {readings.length > 0 && (
        <fieldset className="space-y-2">
          <legend className="mb-2">
            The rule can be read in more than one way. Which reading applies to this contract?
          </legend>
          {readings.map((outcome) => (
            <label
              key={outcome.reading_id}
              className="flex cursor-pointer items-start gap-3 rounded-md border border-line bg-white px-3 py-2.5 has-checked:border-navy"
            >
              <input
                type="radio"
                name={`reading-${finding.id}`}
                checked={readingId === outcome.reading_id}
                onChange={() => chooseReading(outcome.reading_id)}
                className="mt-1"
              />
              <span className="flex-1">
                {rule?.clarification?.readings.find((r) => r.id === outcome.reading_id)
                  ?.description ?? outcome.reading_id}
              </span>
              <VerdictBadge verdict={outcome.verdict} />
            </label>
          ))}
        </fieldset>
      )}

      {!mustChooseReading && (
        <>
          {redline && (
            <div className="rounded-md border border-line bg-white p-3">
              <p className="mb-2 font-medium">Draft replacement</p>
              <p className="font-contract leading-6 text-red-900 line-through decoration-red-400">
                {redline.original.text}
              </p>
              <p className="mt-2 whitespace-pre-wrap font-contract leading-6 text-emerald-900">
                {redline.replacement_text}
              </p>
              <p className="mt-2 text-muted">{redline.explanation}</p>
            </div>
          )}
          {redline && !canAccept && (
            <p className="text-amber-900">
              {redline.required_inputs.length > 0
                ? `You need to supply: ${redline.required_inputs.join(", ")}. Choose "Edit wording" to fill it in.`
                : 'This draft did not pass validation, so it cannot be accepted as it stands. You can still edit it.'}
            </p>
          )}

          <div className="flex flex-wrap gap-2" role="group" aria-label="Decision">
            {modes.map((m) => (
              <button
                key={m}
                type="button"
                aria-pressed={mode === m}
                disabled={m === "APPROVE" && !canAccept}
                onClick={() => chooseMode(m)}
                className={`rounded-md border px-3 py-1.5 font-medium disabled:cursor-not-allowed disabled:opacity-50 ${
                  mode === m ? "border-navy bg-navy text-white" : "border-line bg-white hover:border-navy"
                }`}
              >
                {{ APPROVE: "Accept", EDIT: "Edit wording", REJECT: "Reject", ACKNOWLEDGE: "Acknowledge" }[m]}
              </button>
            ))}
          </div>

          {mode && (
            <div className="space-y-3">
              {mode === "REJECT" && (
                <p className="text-muted">The contract's original wording stays as it is.</p>
              )}
              {mode === "ACKNOWLEDGE" && (
                <p className="text-muted">Records that you have seen this and are changing nothing.</p>
              )}
              {mode === "EDIT" && (
                <label className="block">
                  <span className="font-medium">Final wording</span>
                  <textarea
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                    rows={6}
                    className="mt-1 w-full rounded-md border border-line bg-white px-3 py-2 font-contract leading-6"
                  />
                </label>
              )}
              <label className="block">
                <span className="font-medium">{reasonRequired ? "Reason or comment" : "Reason or comment (optional)"}</span>
                <input
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  className="mt-1 w-full rounded-md border border-line bg-white px-3 py-2"
                />
              </label>
              {blocker && <p className="text-muted">{blocker}</p>}
              <Button
                variant={mode === "REJECT" ? "danger" : "primary"}
                busy={busy}
                disabled={blocker !== null}
                onClick={submit}
              >
                {SUBMIT[mode]}
              </Button>
            </div>
          )}
        </>
      )}
      {error && <Notice tone="error">{error}</Notice>}
    </section>
  );
}
