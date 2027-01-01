import type { ButtonHTMLAttributes, ReactNode } from "react";
import { VERDICT } from "../labels";
import type { Severity, Verdict } from "../types";

type Variant = "primary" | "secondary" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-navy text-white hover:bg-navy-dark",
  secondary: "border border-line bg-white text-ink hover:bg-canvas",
  danger: "border border-red-300 bg-white text-red-800 hover:bg-red-50",
};

export const buttonClass = (variant: Variant = "secondary") =>
  `inline-flex items-center justify-center gap-2 rounded-md px-3.5 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${VARIANTS[variant]}`;

export function Button({
  variant = "secondary",
  busy = false,
  children,
  disabled,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; busy?: boolean }) {
  return (
    <button
      type="button"
      {...props}
      disabled={disabled || busy}
      aria-busy={busy}
      className={buttonClass(variant)}
    >
      {busy && <Spinner />}
      {children}
    </button>
  );
}

export function Spinner() {
  return (
    <span
      aria-hidden
      className="size-4 animate-spin rounded-full border-2 border-current border-t-transparent motion-reduce:animate-none"
    />
  );
}

export function Loading({ label }: { label: string }) {
  return (
    <p role="status" className="flex items-center justify-center gap-3 py-24 text-muted">
      <Spinner /> {label}
    </p>
  );
}

const TONES = {
  neutral: "border-line bg-white text-ink",
  error: "border-red-300 bg-red-50 text-red-900",
  warning: "border-amber-300 bg-amber-50 text-amber-950",
  success: "border-emerald-300 bg-emerald-50 text-emerald-950",
};

export function Notice({
  tone,
  children,
  action,
}: {
  tone: keyof typeof TONES;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={`flex flex-wrap items-center justify-between gap-3 rounded-md border px-4 py-3 text-sm ${TONES[tone]}`}
    >
      <div className="min-w-0 flex-1">{children}</div>
      {action}
    </div>
  );
}

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  const { label, badge } = VERDICT[verdict];
  return (
    <span className={`inline-block whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium ${badge}`}>
      {label}
    </span>
  );
}

export function SeverityLabel({ severity }: { severity: Severity | null }) {
  if (!severity) return null;
  const color = severity === "HIGH" ? "text-red-800" : "text-muted";
  return (
    <span className={`whitespace-nowrap text-xs font-medium ${color}`}>
      {severity[0] + severity.slice(1).toLowerCase()} severity
    </span>
  );
}
