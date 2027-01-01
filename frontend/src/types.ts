// Mirrors backend/app/domain/models.py and the API response models.

export type Verdict =
  | "COMPLIANT"
  | "NON_COMPLIANT"
  | "UNMAPPED"
  | "NOT_ADDRESSED"
  | "NEEDS_CLARIFICATION";
export type Severity = "LOW" | "MEDIUM" | "HIGH";
export type Disposition = "NO_ACTION" | "AUTO_SUGGEST" | "ESCALATE";
export type ReviewAction = "APPROVE" | "EDIT" | "REJECT" | "ACKNOWLEDGE";
export type RunStatus =
  | "QUEUED"
  | "EXTRACTING"
  | "ASSESSING"
  | "REDLINING"
  | "VALIDATING"
  | "AWAITING_REVIEW"
  | "COMPLETED"
  | "FAILED";

export interface Clause {
  id: string;
  kind: "PREAMBLE" | "CLAUSE";
  number: string | null;
  heading: string | null;
  start: number;
  end: number;
}

export interface Contract {
  id: string;
  filename: string;
  canonical_text: string;
  clauses: Clause[];
  pages: { page: number; start: number }[];
  warnings: string[];
}

export interface Span {
  clause_id: string;
  start: number;
  end: number;
  text: string;
}

export interface Provision {
  id: string;
  topic: string;
  evidence: Span;
}

export interface ReadingOutcome {
  reading_id: string;
  verdict: "COMPLIANT" | "NON_COMPLIANT";
}

export interface Finding {
  id: string;
  rule_id: string | null;
  verdict: Verdict;
  severity: Severity | null;
  disposition: Disposition;
  escalation_reasons: string[];
  explanation: { summary: string; severity_basis: string | null };
  reading_outcomes: ReadingOutcome[];
}

export interface Redline {
  id: string;
  reading_id: string | null;
  original: Span;
  replacement_text: string;
  explanation: string;
  required_inputs: string[];
}

export interface Check {
  id: string;
  redline_id: string | null;
  check: string;
  method: "CODE" | "MODEL";
  passed: boolean;
  detail: string;
}

export interface Decision {
  id: string;
  reviewer: string;
  action: ReviewAction;
  final_text: string | null;
  selected_reading_id: string | null;
  reason: string | null;
  policy_warnings: string[];
  decided_at: string;
}

export interface DecisionRequest {
  reviewer: string;
  action: ReviewAction;
  redline_id?: string;
  final_text?: string;
  selected_reading_id?: string;
  reason?: string;
}

export interface FindingView {
  bundle: { finding: Finding; redlines: Redline[]; checks: Check[] };
  provision: Provision | null;
  decisions: Decision[];
}

export interface Run {
  id: string;
  contract_id: string;
  status: RunStatus;
  error: string | null;
  error_code: string | null;
  retryable: boolean;
  retry_at: string | null;
  created_at: string;
}

export type Stage =
  | "extraction"
  | "evidence_check"
  | "assessment"
  | "redline"
  | "second_check"
  | "redline_check"
  | "finalisation";
export type Activity = "queued" | "processing" | "waiting" | "retrying" | "checking" | "saving";

/** A run with its live position, which only GET /runs/{id} returns. */
export interface RunView extends Run {
  done: number;
  total: number;
  queue_ahead: number;
  stage: Stage | "";
  stage_round: number; // 2 or more when a stage had to be repeated
  stages_done: Stage[];
  activity: Activity | "";
  waiting_seconds: number; // until the next request, while waiting or retrying
  elapsed_seconds: number;
}

export interface RunSummary {
  run: Run;
  filename: string;
  high_risks: number;
  findings: number;
  escalated: number;
  undecided: number;
}

export interface Rule {
  id: string;
  topic: string;
  text: string;
  rationale: string;
  severity: Severity;
  clarification: {
    background: string;
    questions: string[];
    readings: { id: string; description: string }[];
  } | null;
}

export interface Playbook {
  version: string;
  rules: Rule[];
}

export interface Health {
  ai_configured: boolean;
  signup_code_required: boolean;
  retention_days: number; // 0 keeps contracts until they are deleted
  guest_idle_hours: number; // a guest session ends after this long without use
  guest_max_days: number; // and after this long in any case
}

export interface Account {
  name: string;
  email: string;
}

export interface ContractSummary {
  id: string;
  filename: string;
  uploaded_at: string;
  reviews: number;
}

export interface ReportItem {
  finding_id: string;
  clause: string | null;
  topic: string;
  evidence: string | null;
  verdict: Verdict;
  severity: Severity | null;
  disposition: Disposition;
  escalation_reasons: string[];
  uncertain: string[];
  summary: string;
  recommendations: { reading_id: string | null; text: string }[];
  checks_total: number;
  failed_checks: string[];
  decision: Decision | null;
}

export interface Report {
  filename: string;
  status: RunStatus;
  generated_at: string;
  playbook_version: string;
  overall_risk: Severity;
  overall_reason: string;
  clauses_reviewed: number;
  high_risks: number;
  medium_risks: number;
  redlines: number;
  verdict_counts: Partial<Record<Verdict, number>>;
  escalated: number;
  decided: number;
  needing_decision: number;
  checks_passed: number;
  checks_total: number;
  rules: { rule_id: string; topic: string; text: string; severity: Severity; clarification: string | null; items: ReportItem[] }[];
  unmapped: ReportItem[];
  not_assessed: string[];
  limitations: string[];
}
