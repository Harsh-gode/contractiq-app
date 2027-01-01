import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { Button, Notice } from "../components/ui";
import { setSession } from "../session";
import type { Health } from "../types";

/** What a guest's session is, how long it lasts, and how to end it now. */
export function SessionPage({ health }: { health: Health }) {
  const navigate = useNavigate();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.deleteGuest();
      navigate("/");
      setSession(null);
    } catch (reason) {
      setError((reason as Error).message);
      setBusy(false);
      setAsking(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-xl space-y-8 px-6 py-10">
      <div>
        <h1 className="text-2xl font-semibold">Your session</h1>
        <p className="mt-1 text-muted">
          You are using ContractIQ as a guest. We don't know your name or email address.
        </p>
      </div>
      <section>
        <h2 className="font-semibold">Your data</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-muted">
          <li>Only this browser can open your contracts and reviews. A link won't work for others.</li>
          <li>
            Your session ends after {health.guest_idle_hours} hours without use, and after{" "}
            {health.guest_max_days} days in any case. Everything in it is then deleted.
          </li>
          <li>
            This is a demo. If its server restarts, everything can be lost sooner, so download the
            reports you need.
          </li>
          <li>If you clear this browser's data, you can't get back to your reviews.</li>
          <li>During a review, contract text is sent to Groq, the AI service.</li>
        </ul>
      </section>
      <section className="space-y-4 rounded-lg border border-red-300 bg-white p-6">
        <h2 className="font-semibold">Delete this session</h2>
        <p className="text-sm">
          This deletes all your contracts, reviews, decisions and reports now. It can't be undone.
        </p>
        {error && <Notice tone="error">{error}</Notice>}
        {asking ? (
          <div className="flex flex-wrap gap-2">
            <Button variant="danger" busy={busy} onClick={remove} autoFocus>
              Yes, delete everything
            </Button>
            <Button disabled={busy} onClick={() => setAsking(false)}>
              Keep
            </Button>
          </div>
        ) : (
          <Button variant="danger" onClick={() => setAsking(true)}>
            Delete my session and data
          </Button>
        )}
      </section>
    </div>
  );
}
