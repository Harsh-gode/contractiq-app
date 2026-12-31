import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { Button, Notice } from "../components/ui";
import { setSession } from "../session";
import type { Account, Health } from "../types";
import { Field } from "./WelcomePage";

export function AccountPage({ account, health }: { account: Account; health: Health }) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const remove = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const password = String(new FormData(event.currentTarget).get("password"));
    setBusy(true);
    setError(null);
    try {
      await api.deleteAccount(password);
      setSession(null);
      navigate("/");
    } catch (reason) {
      setError((reason as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-xl space-y-8 px-6 py-10">
      <div>
        <h1 className="text-2xl font-semibold">Your account</h1>
        <p className="mt-1 break-words text-muted">
          {account.name} · {account.email}
        </p>
      </div>
      <section>
        <h2 className="font-semibold">Your data</h2>
        <p className="mt-1 text-sm text-muted">
          Only you can open your contracts and reviews.{" "}
          {health.retention_days > 0
            ? `Each contract is deleted with its reviews ${health.retention_days} days after upload.`
            : "They are kept until you delete them."}{" "}
          During a review, contract text is sent to Groq, the AI service.
        </p>
      </section>
      <form onSubmit={remove} className="space-y-4 rounded-lg border border-red-300 bg-white p-6">
        <h2 className="font-semibold">Delete this account</h2>
        <p className="text-sm">
          This also deletes all your contracts, reviews, decisions and reports. It can't be undone.
        </p>
        <Field label="Password" name="password" type="password" autoComplete="current-password" />
        {error && <Notice tone="error">{error}</Notice>}
        <Button type="submit" variant="danger" busy={busy}>
          Delete account and data
        </Button>
      </form>
    </div>
  );
}
