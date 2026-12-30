import { Link, Route, Routes } from "react-router-dom";
import { api } from "./api";
import { Button, Loading, Notice } from "./components/ui";
import { useLoad } from "./components/useLoad";
import { HomePage } from "./features/HomePage";
import { ReportPage } from "./features/ReportPage";
import { RunPage } from "./features/RunPage";

const loadSession = async () => {
  const health = await api.health();
  return { health, playbook: await api.playbook() };
};

export function App() {
  const { data, error, reload } = useLoad(loadSession);

  let content;
  if (error && !data) {
    content = (
      <div className="mx-auto max-w-xl px-6 py-24">
        <Notice tone="error" action={<Button onClick={reload}>Try again</Button>}>
          {error.message}
        </Notice>
      </div>
    );
  } else if (!data) {
    content = <Loading label="Loading ContractIQ" />;
  } else {
    content = (
      <>
        {!data.health.ai_configured && (
          <div className="no-print px-6 pt-4">
            <Notice tone="warning">
              New reviews are switched off because no Groq API key is set. You can still open past
              reviews. To enable them, set <code>GROQ_API_KEY</code> in <code>backend/.env</code> and restart the server.
            </Notice>
          </div>
        )}
        <Routes>
          <Route path="/" element={<HomePage aiConfigured={data.health.ai_configured} />} />
          <Route path="/runs/:runId" element={<RunPage playbook={data.playbook} />} />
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

  return (
    <div className="flex min-h-screen flex-col">
      <header className="no-print flex items-center justify-between bg-navy px-6 py-3 text-white">
        <Link to="/" className="text-lg font-semibold tracking-tight">
          ContractIQ
        </Link>
        <Link to="/" className="text-sm hover:underline">
          All reviews
        </Link>
      </header>
      <main className="flex flex-1 flex-col">{content}</main>
    </div>
  );
}
