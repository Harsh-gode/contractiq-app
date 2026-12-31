import { getSession, setSession, type Session } from "./session";
import type {
  Contract,
  ContractSummary,
  Decision,
  DecisionRequest,
  FindingView,
  Health,
  Playbook,
  Report,
  Run,
  RunSummary,
  RunView,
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

// Long enough for a sleeping server to wake, which takes about a minute.
const TIMEOUT_MS = 90_000;
const UPLOAD_TIMEOUT_MS = 180_000;
export const MAX_UPLOAD_BYTES = 10_000_000; // the backend's limit

const UNREACHABLE =
  "The server can't be reached. It may be starting up, so try again in a minute.";
const TOO_SLOW = "The server took too long to answer. Try again.";

const authorization = (): Record<string, string> => {
  const session = getSession();
  return session ? { Authorization: `Bearer ${session.token}` } : {};
};

/** An expired session shows the sign-in page. A wrong password while signed out does not. */
function checkSession(status: number, sent: Record<string, string>) {
  const current = authorization().Authorization;
  if (status === 401 && current && current === sent.Authorization) setSession(null);
}

async function send(path: string, init: RequestInit, timeout: number): Promise<Response> {
  const auth = authorization();
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api${path}`, {
      ...init,
      headers: { ...init.headers, ...auth },
      signal: AbortSignal.timeout(timeout),
    });
  } catch (reason) {
    if ((reason as Error).name === "TimeoutError") {
      throw new ApiError(TOO_SLOW, 0);
    }
    throw new ApiError(UNREACHABLE, 0);
  }
  checkSession(response.status, auth);
  if (!response.ok) throw new ApiError(errorMessage(await response.text(), response.status), response.status);
  return response;
}

async function request<T>(path: string, init: RequestInit = {}, timeout = TIMEOUT_MS): Promise<T> {
  const response = await send(path, init, timeout);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

function errorMessage(body: string, status: number): string {
  try {
    const { detail } = JSON.parse(body);
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((d: { msg: string; loc: string[] }) => `${d.loc.at(-1)}: ${d.msg}`)
        .join("; ");
    }
  } catch {
    // Not JSON, for example a proxy error page.
  }
  return `The server returned an error (${status}).`;
}

const EXTENSIONS = [".pdf", ".docx", ".txt"];

/** fetch cannot report how much of a file was sent, so this uses XMLHttpRequest. */
function upload(file: File, onProgress: (sent: number) => void): Promise<Contract> {
  // Checked here as well, because a refused upload can look like a lost connection.
  if (!EXTENSIONS.some((e) => file.name.toLowerCase().endsWith(e))) {
    return Promise.reject(new ApiError("Upload a .pdf, .docx or .txt file.", 422));
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return Promise.reject(new ApiError("This file is larger than 10 MB.", 413));
  }
  const body = new FormData();
  body.append("file", file);
  const auth = authorization();
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/api/contracts`);
    for (const [name, value] of Object.entries(auth)) xhr.setRequestHeader(name, value);
    xhr.timeout = UPLOAD_TIMEOUT_MS;
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onerror = () => reject(new ApiError(UNREACHABLE, 0));
    xhr.ontimeout = () => reject(new ApiError(TOO_SLOW, 0));
    xhr.onload = () => {
      checkSession(xhr.status, auth);
      if (xhr.status === 201) resolve(JSON.parse(xhr.responseText));
      else reject(new ApiError(errorMessage(xhr.responseText, xhr.status), xhr.status));
    };
    xhr.send(body);
  });
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, {
    method: "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const api = {
  health: () => request<Health>("/health"),
  signUp: (details: { name: string; email: string; password: string; code: string }) =>
    post<Session>("/auth/signup", details),
  signIn: (details: { email: string; password: string }) => post<Session>("/auth/login", details),
  signOut: () => post<void>("/auth/logout"),
  deleteAccount: (password: string) => post<void>("/account/delete", { password }),
  playbook: () => request<Playbook>("/playbook"),
  runs: () => request<RunSummary[]>("/runs"),
  run: (id: string) => request<RunView>(`/runs/${id}`),
  contract: (id: string) => request<Contract>(`/contracts/${id}`),
  contracts: () => request<ContractSummary[]>("/contracts"),
  deleteContract: (id: string) => request<void>(`/contracts/${id}`, { method: "DELETE" }),
  cancelRun: (id: string) => post<Run>(`/runs/${id}/cancel`),
  findings: (runId: string) => request<FindingView[]>(`/runs/${runId}/findings`),
  report: (runId: string) => request<Report>(`/runs/${runId}/report`),
  reportFile: async (runId: string) =>
    (await send(`/runs/${runId}/report.docx`, {}, TIMEOUT_MS)).blob(),
  upload,
  useSample: () => post<Contract>("/contracts/sample"),
  startRun: (contractId: string) => post<Run>(`/contracts/${contractId}/runs`),
  decide: (findingId: string, body: DecisionRequest) =>
    post<Decision>(`/findings/${findingId}/decisions`, body),
  complete: (runId: string, reviewer: string) =>
    post<Run>(`/runs/${runId}/complete`, { reviewer }),
};
