import type {
  Contract,
  Decision,
  DecisionRequest,
  FindingView,
  Health,
  Playbook,
  Report,
  Run,
  RunSummary,
} from "./types";

// Empty when the frontend and backend share an address, as in local development.
const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").trim().replace(/\/+$/, "");

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api${path}`, init);
  } catch {
    throw new ApiError("The server can't be reached. It may be starting up, so try again in a minute.", 0);
  }
  if (!response.ok) throw new ApiError(await errorMessage(response), response.status);
  return (await response.json()) as T;
}

async function errorMessage(response: Response): Promise<string> {
  try {
    const { detail } = await response.json();
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((d: { msg: string; loc: string[] }) => `${d.loc.at(-1)}: ${d.msg}`)
        .join("; ");
    }
  } catch {
    // Not JSON, for example a proxy error page.
  }
  return `The server returned an error (${response.status}).`;
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, {
    method: "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const api = {
  health: () => request<Health>("/health"),
  playbook: () => request<Playbook>("/playbook"),
  runs: () => request<RunSummary[]>("/runs"),
  run: (id: string) => request<Run>(`/runs/${id}`),
  contract: (id: string) => request<Contract>(`/contracts/${id}`),
  findings: (runId: string) => request<FindingView[]>(`/runs/${runId}/findings`),
  report: (runId: string) => request<Report>(`/runs/${runId}/report`),
  upload: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    return request<Contract>("/contracts", { method: "POST", body });
  },
  useSample: () => post<Contract>("/contracts/sample"),
  startRun: (contractId: string) => post<Run>(`/contracts/${contractId}/runs`),
  decide: (findingId: string, body: DecisionRequest) =>
    post<Decision>(`/findings/${findingId}/decisions`, body),
  complete: (runId: string, reviewer: string) =>
    post<Run>(`/runs/${runId}/complete`, { reviewer }),
};
