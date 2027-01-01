import { getSession, setSession, syncSession, type Session } from "./session";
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

/** Shown instead of the server's reason when that is about the AI service behind it. */
export const UNAVAILABLE = "The review could not be completed at this time. Please try again later.";

const authorization = (): Record<string, string> => {
  const session = getSession();
  return session ? { Authorization: `Bearer ${session.token}` } : {};
};

/** A session that has ended is forgotten. A wrong password while signed out changes nothing. */
function checkSession(status: number, sent: Record<string, string>) {
  const current = authorization().Authorization;
  if (status === 401 && current && current === sent.Authorization) setSession(null, true);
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

let opening: Promise<void> | null = null;

/** Opens a guest session if there is none. Nobody has to do or enter anything. */
function openGuest(): Promise<void> {
  const open = async () => {
    syncSession();
    if (getSession()) return;
    const { token } = await post<{ token: string }>("/guest");
    setSession({ token, account: null });
  };
  // Two tabs that start at once must end up in the same session.
  opening ??= (navigator.locks ? navigator.locks.request("contractiq.session", open) : open()).finally(
    () => (opening = null),
  );
  return opening;
}

/** Runs the first step of a new piece of work. If the guest session has ended, a new one is used. */
async function inSession<T>(work: () => Promise<T>): Promise<T> {
  await openGuest();
  const guest = getSession()?.account === null;
  try {
    return await work();
  } catch (reason) {
    if (!(guest && reason instanceof ApiError && reason.status === 401)) throw reason;
    await openGuest();
    return work();
  }
}

export const api = {
  health: () => request<Health>("/health"),
  signUp: (details: { name: string; email: string; password: string; code: string }) =>
    post<Session>("/auth/signup", details),
  signIn: (details: { email: string; password: string }) => post<Session>("/auth/login", details),
  deleteGuest: () => post<void>("/guest/delete"),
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
  upload: async (file: File, onProgress: (sent: number) => void) => {
    // Checked here as well, because a refused upload can look like a lost connection.
    if (!EXTENSIONS.some((e) => file.name.toLowerCase().endsWith(e))) {
      throw new ApiError("Upload a .pdf, .docx or .txt file.", 422);
    }
    if (file.size > MAX_UPLOAD_BYTES) throw new ApiError("This file is larger than 10 MB.", 413);
    return inSession(() => upload(file, onProgress));
  },
  useSample: () => inSession(() => post<Contract>("/contracts/sample")),
  startRun: (contractId: string) =>
    post<Run>(`/contracts/${contractId}/runs`).catch((reason: Error) => {
      // ContractIQ's own limits are explained. Those of the AI service are not the user's concern.
      const internal = reason instanceof ApiError && /groq|api key/i.test(reason.message);
      throw internal ? new ApiError(UNAVAILABLE, reason.status) : reason;
    }),
  decide: (findingId: string, body: DecisionRequest) =>
    post<Decision>(`/findings/${findingId}/decisions`, body),
  complete: (runId: string, reviewer: string) =>
    post<Run>(`/runs/${runId}/complete`, { reviewer }),
};
