import { useRef, useState, type DragEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { Button, Notice, Spinner } from "../components/ui";
import { useLoad } from "../components/useLoad";
import { formatDate, isRunning, STATUS } from "../labels";
import type { Contract, RunSummary } from "../types";

export function HomePage({ aiConfigured }: { aiConfigured: boolean }) {
  const navigate = useNavigate();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<"upload" | "sample" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const history = useLoad(api.runs);

  const start = async (kind: "upload" | "sample", load: () => Promise<Contract>) => {
    setBusy(kind);
    setError(null);
    try {
      const contract = await load();
      const run = await api.startRun(contract.id);
      navigate(`/runs/${run.id}`);
    } catch (reason) {
      setError((reason as Error).message);
      setBusy(null);
    }
  };

  const drop = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file && aiConfigured && !busy) start("upload", () => api.upload(file));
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
          <p className="mt-1 text-sm text-muted">Word (.docx) or text (.txt), up to 2 MB</p>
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
          <input
            ref={input}
            type="file"
            accept=".docx,.txt"
            className="hidden"
            aria-label="Contract file"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) start("upload", () => api.upload(file));
            }}
          />
        </div>
        {error && <Notice tone="error">{error}</Notice>}
      </section>

      <section>
        <h2 className="mb-3 text-lg font-semibold">Past reviews</h2>
        {history.data && history.data.length > 0 && <Summary runs={history.data} />}
        {history.error ? (
          <Notice tone="error" action={<Button onClick={history.reload}>Try again</Button>}>
            {history.error.message}
          </Notice>
        ) : !history.data ? (
          <p role="status" className="flex items-center gap-2 text-muted">
            <Spinner /> Loading reviews
          </p>
        ) : history.data.length === 0 ? (
          <p className="text-muted">No reviews yet. They appear here until the server is restarted.</p>
        ) : (
          <HistoryTable runs={history.data} />
        )}
      </section>
    </div>
  );
}

function Summary({ runs }: { runs: RunSummary[] }) {
  const waiting = runs.filter((r) => r.run.status === "AWAITING_REVIEW");
  const total = (pick: (r: RunSummary) => number) => waiting.reduce((sum, r) => sum + pick(r), 0);
  const figures: [string, number][] = [
    ["Awaiting review", waiting.length],
    ["Findings to decide", total((r) => r.undecided)],
    ["In progress", runs.filter((r) => isRunning(r.run.status)).length],
    ["Completed", runs.filter((r) => r.run.status === "COMPLETED").length],
  ];
  return (
    <dl className="mb-4 grid grid-cols-2 rounded-lg border border-line bg-white sm:grid-cols-4">
      {figures.map(([label, value]) => (
        <div key={label} className="px-4 py-3">
          <dt className="text-sm text-muted">{label}</dt>
          <dd className="text-2xl font-semibold tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function HistoryTable({ runs }: { runs: RunSummary[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-line bg-white">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-line text-muted">
          <tr>
            {["Contract", "Started", "Status", "Escalated", "To decide"].map((h, i) => (
              <th key={h} className={`px-4 py-2.5 font-medium ${i > 2 ? "text-right" : ""}`}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {runs.map(({ run, filename, escalated, undecided }) => {
            const analysed = !isRunning(run.status) && run.status !== "FAILED";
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
                <td className={`px-4 py-3 ${run.status === "FAILED" ? "text-red-800" : ""}`}>
                  {STATUS[run.status]}
                </td>
                <td className="px-4 py-3 text-right tabular-nums">{analysed ? escalated : "–"}</td>
                <td className="px-4 py-3 text-right tabular-nums">{analysed ? undecided : "–"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
