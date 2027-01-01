import type { Contract, ReviewAction, RunStatus, Verdict } from "./types";

export const VERDICT: Record<Verdict, { label: string; badge: string; mark: string }> = {
  NON_COMPLIANT: {
    label: "Non-compliant",
    badge: "bg-red-100 text-red-900",
    mark: "bg-red-100 decoration-red-600",
  },
  NEEDS_CLARIFICATION: {
    label: "Needs clarification",
    badge: "bg-amber-100 text-amber-900",
    mark: "bg-amber-100 decoration-amber-600",
  },
  NOT_ADDRESSED: {
    label: "Not in contract",
    badge: "bg-orange-100 text-orange-900",
    mark: "",
  },
  UNMAPPED: {
    label: "No playbook rule",
    badge: "bg-slate-200 text-slate-800",
    mark: "bg-slate-200 decoration-slate-500",
  },
  COMPLIANT: {
    label: "Compliant",
    badge: "bg-emerald-100 text-emerald-900",
    mark: "bg-emerald-50 decoration-emerald-600",
  },
};

export const REASON: Record<string, string> = {
  QUOTE_NOT_GROUNDED: "The agent's quote could not be matched to the contract",
  RULE_AMBIGUOUS: "The playbook rule itself is unclear",
  PROVISION_AMBIGUOUS: "The contract wording is unclear",
  ASSESSMENT_INCOMPLETE: "The assessment could not be completed",
  NO_PLAYBOOK_POSITION: "No confirmed playbook rule applies",
  POSSIBLE_RULE_MISSED: "The wording suggests a playbook rule that no agent applied",
  CONTRACT_SILENT: "The contract says nothing on this rule",
  VALIDATOR_DISAGREES: "The blind validator did not confirm the finding",
  REDLINE_MISSING: "No usable replacement wording was drafted",
  REDLINE_FAILS_RULE: "The draft wording did not pass validation",
  MISSING_INPUT: "The draft needs a decision only a person can make",
  RULE_MANDATES_ESCALATION: "The playbook requires escalation for this rule",
  HIGH_SEVERITY: "High-severity rules always go to a person",
};

/** Reasons that put the result itself in doubt, as in backend/app/review/report.py. */
export const UNCERTAIN = new Set([
  "QUOTE_NOT_GROUNDED",
  "RULE_AMBIGUOUS",
  "PROVISION_AMBIGUOUS",
  "ASSESSMENT_INCOMPLETE",
  "VALIDATOR_DISAGREES",
  "POSSIBLE_RULE_MISSED",
]);

export const CHECK: Record<string, string> = {
  QUOTE_GROUNDED: "Evidence matches the contract",
  RULE_RETRIEVED: "Rule reference is genuine",
  TOPIC_MATCH: "Wording matches the rule applied",
  ASSESSMENT_COMPLETED: "Assessment completed",
  BLIND_VERDICT: "Blind second verdict agrees",
  REDLINE_RULE: "Draft meets the rule",
  REDLINE_SCOPE: "Draft changes nothing else",
  ESCALATION_KEPT: "Mandatory escalation kept",
};

export const ACTION: Record<ReviewAction, string> = {
  APPROVE: "Accepted draft",
  EDIT: "Edited wording",
  REJECT: "Rejected change",
  ACKNOWLEDGE: "Acknowledged",
};

export const STATUS: Record<RunStatus, string> = {
  QUEUED: "Queued",
  EXTRACTING: "Extracting clauses",
  ASSESSING: "Assessing against playbook",
  REDLINING: "Drafting redlines",
  VALIDATING: "Running the blind second check",
  AWAITING_REVIEW: "Awaiting your review",
  COMPLETED: "Completed",
  FAILED: "Failed",
};

const TOPICS: Record<string, string> = {
  LIABILITY_CAP: "Liability cap",
  LIABILITY_EXCLUSION: "Excluded losses",
  TERMINATION_CONVENIENCE: "Termination notice",
  AUTO_RENEWAL: "Auto-renewal",
  DATA_OWNERSHIP: "Data ownership",
  INDEMNIFICATION: "Indemnification",
  PAYMENT_TERMS: "Payment terms",
  LATE_PAYMENT: "Late payment",
  GOVERNING_LAW: "Governing law",
  CONFIDENTIALITY: "Confidentiality",
  GENERAL: "General terms",
  OTHER: "Other terms",
};
export const topicLabel = (topic: string) => TOPICS[topic] ?? topic;

export const isRunning = (status: RunStatus) =>
  !["AWAITING_REVIEW", "COMPLETED", "FAILED"].includes(status);

export const formatDate = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

/** The page a position falls on, or null for files without pages. */
export const pageAt = (contract: Contract, offset: number): number | null =>
  contract.pages.findLast((p) => p.start <= offset)?.page ?? null;
