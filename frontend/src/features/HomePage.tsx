import { useCallback, useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { DeleteContract } from "../components/DeleteContract";
import { Button, Notice, Spinner } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { formatDate, isRunning, STATUS } from "../labels";
import type { Contract, ContractSummary, Health, RunSummary } from "../types";

const loadHistory = () => Promise.all([api.runs(), api.contracts()]);

export function HomePage({ health }: { health: Health }) {
  const aiConfigured = health.ai_configured;
  const navigate = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<"upload" | "sample" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [sent, setSent] = useState(0);
  const history = useLoad(loadHistory);
  const [runs, contracts] = history.data ?? [null, []];
  const unreviewed = contracts.filter((c) => c.reviews === 0);

  // An uploaded file is checked by the user first. The sample's text is known to be good.
  const start = async (kind: "upload" | "sample", load: () => Promise<Contract>) => {
    setBusy(kind);
    setError(null);
    try {
      const contract = await load();
      if (kind === "upload") {
        navigate(`/contracts/${contract.id}`);
        return;
      }
      const run = await api.startRun(contract.id);
      navigate(`/runs/${run.id}`);
    } catch (reason) {
      setError((reason as Error).message);
      setBusy(null);
    }
  };

  const upload = (file: File) => {
    setSent(0);
    start("upload", () => api.upload(file, setSent));
  };

  const deleted = useCallback(() => {
    setError(null);
    history.reload();
  }, [history.reload]);

  const drop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file && aiConfigured && !busy) upload(file);
  };

  return (
    <div className="mx-auto w-full max-w-5xl space-y-10 px-6 py-10">
      <section className="space-y-5">
        <div>
          <h1 className="text-2xl font-semibold">Review a contract</h1>
          <p className="mt-1 max-w-2xl text-muted">
            ContractIQ checks each clause against the playbook, quotes the exact wording and drafts
            replacement language. You decide on every change.
          </p>
        </div>
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={drop}
          className={`rounded-lg border-2 border-dashed px-6 py-10 text-center ${
            dragging ? "border-navy bg-blue-50" : "border-line bg-white"
          }`}
        >
          <p className="font-medium">Drop a contract here</p>
          <p className="mt-1 text-sm text-muted">
            PDF, Word (.docx) or text (.txt), up to 10 MB. PDFs need selectable text, not scans.
          </p>
          <div className="mt-5 flex flex-wrap justify-center gap-3">
            <Button
              variant="primary"
              busy={busy === "upload"}
              disabled={!aiConfigured || busy !== null}
              onClick={() => input.current?.click()}
            >
              Choose a file
            </Button>
            <Button
              busy={busy === "sample"}
              disabled={!aiConfigured || busy !== null}
              onClick={() => start("sample", api.useSample)}
            >
              Use the sample contract
            </Button>
          </div>
          {busy === "upload" && (
            <div className="mx-auto mt-5 max-w-xs text-sm" role="status">
              {sent < 1 ? (
                <>
                  <progress aria-label="Upload" className="w-full accent-navy" value={sent} />
                  <p className="text-muted">Uploading, {Math.floor(sent * 100)}%</p>
                </>
              ) : (
                <p className="text-muted">Uploaded. Reading the document.</p>
              )}
            </div>
          )}
          <input
            ref={input}
            type="file"
            accept=".pdf,.docx,.txt"
            className="hidden"
            aria-label="Contract file"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) upload(file);
            }}
          />
        </div>
        {error && <Notice tone="error">{error}</Notice>}
        <p className="text-sm text-muted">
          AI-assisted analysis, not legal advice. Contract text is sent to Groq during a review.
          {health.retention_days > 0 && ` Uploads are deleted after ${health.retention_days} days.`}
        </p>
      </section>

      <section>
        <h2 className="mb-3 text-lg font-semibold">Past reviews</h2>
        {runs && runs.length > 0 && <Summary runs={runs} />}
        {history.error ? (
          <Notice tone="error" action={<Button onClick={history.reload}>Try again</Button>}>
            {history.error.message}
          </Notice>
        ) : !runs ? (
          <p role="status" className="flex items-center gap-2 text-muted">
            <Spinner /> Loading reviews
          </p>
        ) : runs.length === 0 ? (
          <p className="text-muted">No reviews yet. Upload a contract, or try the sample.</p>
        ) : (
          <HistoryTable runs={runs} onDeleted={deleted} onError={setError} />
        )}
      </section>

      {unreviewed.length > 0 && (
        <section>
          <h2 className="mb-3 text-lg font-semibold">Uploaded, not reviewed</h2>
          <Uploads contracts={unreviewed} onDeleted={deleted} onError={setError} />
        </section>
      )}
    </div>
  );
}

interface Deletable {
  onDeleted: () => void;
  onError: (message: string) => void;
}

function Uploads({ contracts, ...actions }: { contracts: ContractSummary[] } & Deletable) {
  return (
    <ul className="divide-y divide-line rounded-lg border border-line bg-white text-sm">
      {contracts.map((contract) => (
        <li key={contract.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
          <span className="min-w-0">
            <Link
              to={`/contracts/${contract.id}`}
              className="break-words font-medium text-navy hover:underline"
            >
              {contract.filename}
            </Link>
            <span className="block text-muted">Uploaded {formatDate(contract.uploaded_at)}</span>
          </span>
          <DeleteContract contractId={contract.id} filename={contract.filename} {...actions} />
        </li>
      ))}
    </ul>
  );
}

function Summary({ runs }: { runs: RunSummary[] }) {
  const waiting = runs.filter((r) => r.run.status === "AWAITING_REVIEW");
  const total = (pick: (r: RunSummary) => number) => waiting.reduce((sum, r) => sum + pick(r), 0);
  const figures: [string, number][] = [
    ["Awaiting review", waiting.length],
    ["Findings to decide", total((r) => r.undecided)],
    ["High risks", total((r) => r.high_risks)],
    ["In progress", runs.filter((r) => isRunning(r.run.status)).length],
    ["Completed", runs.filter((r) => r.run.status === "COMPLETED").length],
  ];
  return (
    <dl className="mb-4 grid grid-cols-2 rounded-lg border border-line bg-white sm:grid-cols-5">
      {figures.map(([label, value]) => (
        <div key={label} className="px-4 py-3">
          <dt className="text-sm text-muted">{label}</dt>
          <dd className="text-2xl font-semibold tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function HistoryTable({ runs, ...actions }: { runs: RunSummary[] } & Deletable) {
  return (
    <div className="relative overflow-x-auto rounded-lg border border-line bg-white">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-line text-muted">
          <tr>
            {["Contract", "Started", "Status", "High risks", "Escalated", "To decide", ""].map((h, i) => (
              <th key={h} className={`px-4 py-2.5 font-medium ${i > 2 ? "text-right" : ""}`}>
                {h || <span className="sr-only">Delete</span>}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {runs.map(({ run, filename, high_risks, escalated, undecided }) => {
            const analysed = !isRunning(run.status) && run.status !== "FAILED";
            const stopped = run.error_code === "cancelled";
            return (
              <tr key={run.id} className="border-b border-line last:border-0">
                <td className="px-4 py-3">
                  <Link to={`/runs/${run.id}`} className="font-medium text-navy hover:underline">
                    {filename}
                  </Link>
                </td>
                <td className="whitespace-nowrap px-4 py-3 text-muted">
                  {formatDate(run.created_at)}
                </td>
                <td className={`px-4 py-3 ${run.status === "FAILED" && !stopped ? "text-red-800" : ""}`}>
                  {stopped ? "Stopped" : STATUS[run.status]}
                </td>
                <td className="px-4 py-3 text-right tabular-nums">{analysed ? high_risks : "–"}</td>
                <td className="px-4 py-3 text-right tabular-nums">{analysed ? escalated : "–"}</td>
                <td className="px-4 py-3 text-right tabular-nums">{analysed ? undecided : "–"}</td>
                <td className="px-4 py-3 text-right">
                  {!isRunning(run.status) && (
                    <DeleteContract contractId={run.contract_id} filename={filename} {...actions} />
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
