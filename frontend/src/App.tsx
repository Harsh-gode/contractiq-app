import { useEffect, useState } from "react";
import { Link, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { api } from "./api";
import { Button, buttonClass, Loading, Notice } from "./components/ui";
import { useLoad } from "./components/useLoad";
import { AccountPage } from "./features/AccountPage";
import { HomePage } from "./features/HomePage";
import { PreviewPage } from "./features/PreviewPage";
import { ReportPage } from "./features/ReportPage";
import { RunPage } from "./features/RunPage";
import { SessionPage } from "./features/SessionPage";
import { SignInPage } from "./features/SignInPage";
import { setSession, useSession, useSessionEnded, type Session } from "./session";
import type { Health } from "./types";

/** A sleeping server needs about a minute, so say so rather than look broken. */
function Starting() {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 4000);
    return () => clearTimeout(timer);
  }, []);
  return (
    <Loading
      label={
        slow ? "The server is waking up. This can take about a minute." : "Loading ContractIQ"
      }
    />
  );
}

export function App() {
  const { data: health, error, reload } = useLoad(api.health);
  const session = useSession();
  const navigate = useNavigate();
  const failure = error && !health ? error.message : null;

  // What needs the server's answer first. The upload page does not wait for it.
  const ready = (page: (health: Health) => React.ReactNode) =>
    failure ? <Failure message={failure} onRetry={reload} /> : health ? page(health) : <Starting />;
  // Contracts and reviews open only in the session that made them.
  const own = (page: (health: Health, session: Session) => React.ReactNode) =>
    session ? ready((loaded) => page(loaded, session)) : <NoSession />;

  const signOut = () => {
    api.signOut().catch(() => {}); // the token is forgotten here whatever the server says
    setSession(null);
    navigate("/"); // the next user must not land on this one's page
  };

  return (
    <div className="flex min-h-screen flex-col">
      <header className="no-print flex flex-wrap items-center justify-between gap-x-6 gap-y-1 bg-navy px-6 py-3 text-white">
        <Link to="/" className="text-lg font-semibold tracking-tight">
          ContractIQ
        </Link>
        {session && (
          <nav aria-label="Main" className="flex items-center gap-5 text-sm">
            <Link to="/" className="hover:underline">
              All reviews
            </Link>
            {session.account ? (
              <>
                <Link to="/account" className="hover:underline">
                  Account
                </Link>
                <button type="button" className="cursor-pointer hover:underline" onClick={signOut}>
                  Sign out
                </button>
              </>
            ) : (
              <Link to="/session" className="hover:underline">
                Your session
              </Link>
            )}
          </nav>
        )}
      </header>
      {/* The key drops everything the last user loaded. */}
      <main key={session?.account ? session.token : "guest"} className="flex flex-1 flex-col">
        {health && !health.ai_configured && (
          <div className="no-print px-6 pt-4">
            <Notice tone="warning">
              New reviews are switched off because no Groq API key is set. You can still open past
              reviews. To enable them, set <code>GROQ_API_KEY</code> on the backend server and restart
              it.
            </Notice>
          </div>
        )}
        <Routes>
          <Route
            path="/"
            element={<HomePage health={health} failure={failure} onRetry={reload} />}
          />
          <Route
            path="/signin"
            element={
              session?.account ? <Navigate to="/" replace /> : ready((h) => <SignInPage health={h} />)
            }
          />
          <Route
            path="/account"
            element={
              session?.account ? (
                ready((h) => <AccountPage account={session.account!} health={h} />)
              ) : (
                <Navigate to="/signin" replace />
              )
            }
          />
          <Route
            path="/session"
            element={
              session && !session.account ? (
                ready((h) => <SessionPage health={h} />)
              ) : (
                <Navigate to="/" replace />
              )
            }
          />
          <Route
            path="/contracts/:contractId"
            element={own((h) => <PreviewPage aiConfigured={h.ai_configured} />)}
          />
          <Route
            path="/runs/:runId"
            element={own((_, { account }) => (
              <Review reviewer={account?.name ?? "Guest reviewer"} />
            ))}
          />
          <Route path="/runs/:runId/report" element={own(() => <ReportPage />)} />
          <Route
            path="*"
            element={
              <p className="py-24 text-center text-muted">
                This page doesn't exist. <Link className="underline" to="/">Go to the start page</Link>
              </p>
            }
          />
        </Routes>
      </main>
    </div>
  );
}

function Review({ reviewer }: { reviewer: string }) {
  const { data: playbook, error, reload } = useLoad(api.playbook);
  if (playbook) return <RunPage playbook={playbook} reviewer={reviewer} />;
  return error ? <Failure message={error.message} onRetry={reload} /> : <Starting />;
}

/** A page of a session that has ended, or a link from somebody else's. */
function NoSession() {
  const ended = useSessionEnded();
  return (
    <div className="mx-auto w-full max-w-xl space-y-4 px-6 py-24 text-center">
      <h1 className="text-2xl font-semibold">
        {ended ? "Your session has ended" : "This page can't be opened here"}
      </h1>
      <p className="text-muted">
        {ended
          ? "It expired, or the demo server restarted. Its contracts and reviews are no longer available."
          : "Contracts and reviews open only in the browser that uploaded them, and only until its session ends."}
      </p>
      <div>
        <Link to="/" className={buttonClass("primary")}>
          Start a new review
        </Link>
      </div>
    </div>
  );
}

function Failure({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="mx-auto w-full max-w-xl px-6 py-24">
      <Notice tone="error" action={<Button onClick={onRetry}>Try again</Button>}>
        {message}
      </Notice>
    </div>
  );
}
