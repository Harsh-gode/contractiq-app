import { useSyncExternalStore } from "react";
import type { Account } from "./types";

/** The signed-in user. The token is kept in this browser only, until sign-out or expiry. */
export interface Session {
  token: string;
  account: Account;
}

const KEY = "contractiq.session";
const listeners = new Set<() => void>();
let current = read();

function read(): Session | null {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return saved?.token && saved?.account?.name ? saved : null;
  } catch {
    return null;
  }
}

export const getSession = () => current;

export function setSession(session: Session | null) {
  current = session;
  if (session) localStorage.setItem(KEY, JSON.stringify(session));
  else localStorage.removeItem(KEY);
  listeners.forEach((notify) => notify());
}

// Signing out in one tab signs out the others.
window.addEventListener("storage", (event) => {
  if (event.key !== KEY && event.key !== null) return;
  current = read();
  listeners.forEach((notify) => notify());
});

export const useSession = () =>
  useSyncExternalStore((notify) => {
    listeners.add(notify);
    return () => listeners.delete(notify);
  }, getSession);
