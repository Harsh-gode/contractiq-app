import { useState, type FormEvent, type InputHTMLAttributes } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Button, Notice } from "../components/ui";
import { setSession, useSession } from "../session";
import type { Health } from "../types";

/** Optional. Nobody needs an account to review a contract. */
export function SignInPage({ health }: { health: Health }) {
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const session = useSession();
  const joining = mode === "signup";

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "");
    setBusy(true);
    setError(null);
    try {
      const details = { email: text("email"), password: text("password") };
      setSession(
        joining
          ? await api.signUp({ ...details, name: text("name"), code: text("code") })
          : await api.signIn(details),
      );
    } catch (reason) {
      setError((reason as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-md space-y-5 px-6 py-12">
      <p className="text-sm text-muted">
        You don't need an account to review a contract.{" "}
        <Link to="/" className="text-navy underline">
          Upload one now
        </Link>
      </p>
      {session && (
        <Notice tone="warning">
          Your guest reviews are not moved to the account, and this browser can't open them after you
          sign in. Download your reports first.
        </Notice>
      )}
      <form
        // A new form for each mode, so a password typed for one is not sent to the other.
        key={mode}
        onSubmit={submit}
        className="space-y-4 rounded-lg border border-line bg-white p-6"
      >
        <h1 className="text-lg font-semibold">{joining ? "Create an account" : "Sign in"}</h1>
        {joining && <Field label="Name" name="name" autoComplete="name" maxLength={80} />}
        <Field label="Email" name="email" type="email" autoComplete="email" />
        <Field
          label="Password"
          name="password"
          type="password"
          autoComplete={joining ? "new-password" : "current-password"}
          minLength={joining ? 10 : undefined}
          maxLength={128}
          hint={joining ? "At least 10 characters." : undefined}
        />
        {joining && health.signup_code_required && (
          <Field label="Invitation code" name="code" autoComplete="off" />
        )}
        {error && <Notice tone="error">{error}</Notice>}
        <Button type="submit" variant="primary" busy={busy}>
          {joining ? "Create account" : "Sign in"}
        </Button>
        <p className="text-sm text-muted">
          {joining ? "Already have an account? " : "New here? "}
          <button
            type="button"
            className="text-navy underline"
            onClick={() => {
              setMode(joining ? "signin" : "signup");
              setError(null);
            }}
          >
            {joining ? "Sign in instead" : "Create an account"}
          </button>
        </p>
        {joining && health.retention_days > 0 && (
          <p className="text-xs text-muted">
            Contracts and reviews are deleted {health.retention_days} days after upload. You can
            delete them sooner. Contract text is sent to Groq, the AI service, for analysis.
          </p>
        )}
      </form>
    </div>
  );
}

export function Field({
  label,
  hint,
  ...input
}: { label: string; hint?: string } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="block text-sm">
      <span className="font-medium">{label}</span>
      <input required className="mt-1 w-full rounded-md border border-line px-3 py-2" {...input} />
      {hint && <span className="mt-1 block text-xs text-muted">{hint}</span>}
    </label>
  );
}
