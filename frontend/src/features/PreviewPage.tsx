import { useCallback, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError } from "../api";
import { DeleteContract } from "../components/DeleteContract";
import { Button, buttonClass, Loading, Notice } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { isRunning, pageAt } from "../labels";

/** Shows what was read from the file, so problems are seen before a review uses up quota. */
export function PreviewPage({ aiConfigured }: { aiConfigured: boolean }) {
  const { contractId = "" } = useParams();
  const navigate = useNavigate();
  const { data: contract, error, reload } = useLoad(
    useCallback(() => api.contract(contractId), [contractId]),
  );
  const [busy, setBusy] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);

  if (!contract) {
    if (!error) return <Loading label="Loading the extracted text" />;
    return (
      <div className="mx-auto w-full max-w-xl px-6 py-24">
        <Notice tone="error" action={<Button onClick={reload}>Try again</Button>}>
          {error.status === 404
            ? "This contract was not found. It may have been deleted. Upload the file again."
            : error.message}
        </Notice>
      </div>
    );
  }

  const start = async () => {
    setBusy(true);
    setStartError(null);
    try {
      navigate(`/runs/${(await api.startRun(contract.id)).id}`);
    } catch (reason) {
      // Already running, for example after a double click or in another tab: show that review.
      if (reason instanceof ApiError && reason.status === 409) {
        const runs = await api.runs().catch(() => []);
        const active = runs.find((r) => r.run.contract_id === contract.id && isRunning(r.run.status));
        if (active) return navigate(`/runs/${active.run.id}`);
      }
      setStartError((reason as Error).message);
      setBusy(false);
    }
  };

  const clauses = contract.clauses.filter((c) => c.kind === "CLAUSE").length;
  const facts = [
    contract.pages.length > 0 && `${contract.pages.at(-1)!.page} pages`,
    `${clauses} clauses`,
    `${contract.canonical_text.length.toLocaleString()} characters`,
  ].filter(Boolean);

  let page: number | null = null;
  return (
    <div className="mx-auto w-full max-w-3xl space-y-5 px-6 py-10">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold">Check the extracted text</h1>
          <p className="mt-1 break-words text-muted">
            {contract.filename} · {facts.join(" · ")}
          </p>
        </div>
        <div className="flex flex-wrap gap-3">
          <DeleteContract
            contractId={contract.id}
            filename={contract.filename}
            onDeleted={() => navigate("/")}
            onError={setStartError}
          />
          <Link to="/" className={buttonClass()}>
            Choose another file
          </Link>
          <Button variant="primary" busy={busy} disabled={!aiConfigured} onClick={start}>
            Analyse Contract
          </Button>
        </div>
      </div>
      <p className="text-muted">
        This is the text the review will use. If a clause is missing or out of order, upload a
        different copy before you start.
      </p>
      {startError && <Notice tone="error">{startError}</Notice>}
      {contract.warnings.map((warning) => (
        <Notice key={warning} tone="warning">
          {warning}
        </Notice>
      ))}
      <article
        aria-label="Extracted text"
        className="space-y-4 rounded-sm border border-line bg-white px-6 py-8 font-contract text-[0.95rem] leading-7 sm:px-8"
      >
        {contract.clauses.map((clause) => {
          const clausePage = pageAt(contract, clause.start);
          const turned = clausePage !== page;
          page = clausePage;
          return (
            <div key={clause.id}>
              {turned && clausePage && (
                <p className="mb-2 border-b border-line pb-1 font-sans text-xs text-muted">
                  Page {clausePage}
                </p>
              )}
              <p className="whitespace-pre-wrap break-words">
                {contract.canonical_text.slice(clause.start, clause.end)}
              </p>
            </div>
          );
        })}
      </article>
    </div>
  );
}
