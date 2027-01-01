import { useSyncExternalStore } from "react";
import type { Account } from "./types";

/** A guest's session, or that of a signed-in user. The token is kept in this browser only. */
export interface Session {
  token: string;
  account: Account | null; // null for a guest
}

const KEY = "contractiq.session";
const listeners = new Set<() => void>();
let current = read();
let ended = false; // the server no longer knows the last session

function read(): Session | null {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null");
    if (!saved?.token) return null;
    return saved.account === null || saved.account?.name ? saved : null;
  } catch {
    return null;
  }
}

const notifyAll = () => listeners.forEach((notify) => notify());

export const getSession = () => current;

export function setSession(session: Session | null, hasEnded = false) {
  current = session;
  ended = hasEnded;
  try {
    if (session) localStorage.setItem(KEY, JSON.stringify(session));
    else localStorage.removeItem(KEY);
  } catch {
    // Storage is blocked: the session lasts until this tab is closed or reloaded.
  }
  notifyAll();
}

/** Take over a session that another tab has just opened. */
export function syncSession() {
  const saved = read();
  if (saved && saved.token !== current?.token) setSession(saved);
}

// Leaving in one tab leaves in the others.
window.addEventListener("storage", (event) => {
  if (event.key !== KEY && event.key !== null) return;
  current = read();
  if (current) ended = false;
  notifyAll();
});

const subscribe = (notify: () => void) => {
  listeners.add(notify);
  return () => listeners.delete(notify);
};

export const useSession = () => useSyncExternalStore(subscribe, getSession);
export const useSessionEnded = () => useSyncExternalStore(subscribe, () => ended);
