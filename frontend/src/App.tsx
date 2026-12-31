import { useEffect, useState } from "react";
import { Link, Route, Routes, useNavigate } from "react-router-dom";
import { api } from "./api";
import { Button, Loading, Notice } from "./components/ui";
import { useLoad } from "./components/useLoad";
import { AccountPage } from "./features/AccountPage";
import { HomePage } from "./features/HomePage";
import { PreviewPage } from "./features/PreviewPage";
import { ReportPage } from "./features/ReportPage";
import { RunPage } from "./features/RunPage";
import { WelcomePage } from "./features/WelcomePage";
import { setSession, useSession } from "./session";
import type { Account, Health } from "./types";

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

  let content;
  if (error && !health) {
    content = <Failure message={error.message} onRetry={reload} />;
  } else if (!health) {
    content = <Starting />;
  } else if (!session) {
    content = <WelcomePage health={health} />;
  } else {
    // The key drops everything the last user loaded.
    content = <SignedIn key={session.token} account={session.account} health={health} />;
  }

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
            <Link to="/account" className="hover:underline">
              Account
            </Link>
            <button type="button" className="cursor-pointer hover:underline" onClick={signOut}>
              Sign out
            </button>
          </nav>
        )}
      </header>
      <main className="flex flex-1 flex-col">{content}</main>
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

function SignedIn({ account, health }: { account: Account; health: Health }) {
  const { data: playbook, error, reload } = useLoad(api.playbook);
  if (!playbook) {
    return error ? <Failure message={error.message} onRetry={reload} /> : <Starting />;
  }
  return (
    <>
      {!health.ai_configured && (
        <div className="no-print px-6 pt-4">
          <Notice tone="warning">
            New reviews are switched off because no Groq API key is set. You can still open past
            reviews. To enable them, set <code>GROQ_API_KEY</code> on the backend server and restart it.
          </Notice>
        </div>
      )}
      <Routes>
        <Route path="/" element={<HomePage health={health} />} />
        <Route path="/account" element={<AccountPage account={account} health={health} />} />
        <Route
          path="/contracts/:contractId"
          element={<PreviewPage aiConfigured={health.ai_configured} />}
        />
        <Route
          path="/runs/:runId"
          element={<RunPage playbook={playbook} reviewer={account.name} />}
        />
        <Route path="/runs/:runId/report" element={<ReportPage />} />
        <Route
          path="*"
          element={
            <p className="py-24 text-center text-muted">
              This page doesn't exist. <Link className="underline" to="/">Go to all reviews</Link>
            </p>
          }
        />
      </Routes>
    </>
  );
}
