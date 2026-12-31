import { useState, type FormEvent, type InputHTMLAttributes } from "react";
import { api } from "../api";
import { Button, Notice } from "../components/ui";
import { setSession } from "../session";
import type { Health } from "../types";

const POINTS = [
  ["Evidence you can check", "Findings quote the exact contract wording, matched to the original in code, with the clause and, for a PDF, the page."],
  ["A second, independent check", "Another agent judges each term without seeing the first answer. When they disagree, you are told."],
  ["Replacement wording", "Terms that break your playbook come with a draft that is checked against the same rule."],
  ["You decide", "Nothing is accepted without a person. The report records each decision and what is still open."],
];

export function WelcomePage({ health }: { health: Health }) {
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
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
    <div className="mx-auto grid w-full max-w-5xl gap-10 px-6 py-12 lg:grid-cols-[minmax(0,1fr)_22rem] lg:gap-16">
      <section>
        <h1 className="text-3xl font-semibold">Know what a contract commits you to</h1>
        <p className="mt-3 max-w-xl text-muted">
          ContractIQ reads a PDF, Word or text contract, compares every clause with your playbook and
          shows what breaks it, where, and how to fix it.
        </p>
        <dl className="mt-8 space-y-5">
          {POINTS.map(([title, detail]) => (
            <div key={title} className="border-l-2 border-navy pl-4">
              <dt className="font-medium">{title}</dt>
              <dd className="mt-0.5 text-sm text-muted">{detail}</dd>
            </div>
          ))}
        </dl>
        <p className="mt-8 max-w-xl text-sm text-muted">
          ContractIQ is AI-assisted. It supports a reviewer and is not a substitute for qualified
          legal advice.
        </p>
      </section>

      <form
        // A new form for each mode, so a password typed for one is not sent to the other.
        key={mode}
        onSubmit={submit}
        className="h-fit space-y-4 rounded-lg border border-line bg-white p-6"
      >
        <h2 className="text-lg font-semibold">{joining ? "Create an account" : "Sign in"}</h2>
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
