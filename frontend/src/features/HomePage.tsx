import { useCallback, useEffect, useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { DeleteContract } from "../components/DeleteContract";
import { Button, Notice, Spinner } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { formatDate, isRunning, STATUS } from "../labels";
import { useSession, useSessionEnded } from "../session";
import type { Contract, ContractSummary, Health, RunSummary } from "../types";

type History = [RunSummary[], ContractSummary[]];

const POINTS = [
  ["Evidence you can check", "Findings quote the exact contract wording, matched to the original in code, with the clause and, for a PDF, the page."],
  ["A second, independent check", "Another agent judges each term without seeing the first answer. When they disagree, you are told."],
  ["Replacement wording", "Terms that break the playbook come with a draft that is checked against the same rule."],
  ["You decide", "The AI only suggests. The report keeps its findings apart from your decisions."],
];

/** `health` is null until the server has answered. Choosing a file does not have to wait for that. */
export function HomePage({
  health,
  failure,
  onRetry,
}: {
  health: Health | null;
  failure: string | null;
  onRetry: () => void;
}) {
  const session = useSession();
  const ended = useSessionEnded();
  const token = session?.token;
  const guest = !session?.account;
  const aiConfigured = health?.ai_configured ?? true;
  const navigate = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<"upload" | "sample" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [sent, setSent] = useState(0);
  const history = useLoad(
    useCallback(
      async (): Promise<History> => (token ? Promise.all([api.runs(), api.contracts()]) : [[], []]),
      [token],
    ),
  );
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 4000);
    return () => clearTimeout(timer);
  }, []);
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
        {failure ? (
          <Notice tone="error" action={<Button onClick={onRetry}>Try again</Button>}>
            {failure}
          </Notice>
        ) : (
          !health &&
          slow && (
            <Notice tone="warning">
              The server is waking up, which can take about a minute. You can choose a file already.
            </Notice>
          )
        )}
        {ended && !session && (
          <Notice tone="warning">
            Your last session has ended, and its contracts and reviews are no longer available. Upload a
            contract to start a new one.
          </Notice>
        )}
        <div>
          <h1 className="text-3xl font-semibold">Know what your contract commits you to.</h1>
          <p className="mt-2 max-w-2xl text-muted">
            Upload your contract. Let AI identify risks, explain problematic clauses and suggest better
            wording. No account needed.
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
              Upload Your Contract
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
          ContractIQ is AI-assisted and is not a substitute for qualified legal advice. Contract text is
          sent to Groq, the AI service, during a review.{" "}
          {health &&
            (guest
              ? `Only this browser can open your contracts. They are deleted after ${health.guest_idle_hours} hours without use, or ${health.guest_max_days} days at most, and sooner if this demo server restarts.`
              : health.retention_days > 0 && `Uploads are deleted after ${health.retention_days} days.`)}
        </p>
      </section>

      {session && (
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
      )}

      {unreviewed.length > 0 && (
        <section>
          <h2 className="mb-3 text-lg font-semibold">Uploaded, not reviewed</h2>
          <Uploads contracts={unreviewed} onDeleted={deleted} onError={setError} />
        </section>
      )}

      {!session && (
        <section aria-label="What you get" className="space-y-8">
          <dl className="grid gap-5 sm:grid-cols-2">
            {POINTS.map(([title, detail]) => (
              <div key={title} className="border-l-2 border-navy pl-4">
                <dt className="font-medium">{title}</dt>
                <dd className="mt-0.5 text-sm text-muted">{detail}</dd>
              </div>
            ))}
          </dl>
          <p className="text-sm text-muted">
            Have an account from before?{" "}
            <Link to="/signin" className="text-navy underline">
              Sign in
            </Link>
          </p>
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
