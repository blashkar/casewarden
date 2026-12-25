// Generated from openapi.json by `casewarden-openapi`; do not edit. The agent service's response models
// (services/agent/src/casewarden/api_models.py) are the source.

export type Answer = {
  abstained: boolean;
  quotes: string[];
  sources: Source[];
  summary: string | null;
  summary_verified: false;
};

export type CaseDetail = {
  id: string;
  opened_on: string;
  customer: string | null;
  complaint: Complaint | null;
  documents: CaseDocument[];
  runs: CaseRun[];
};

export type CaseDocument = {
  id: string;
  kind: "policy" | "call_notes" | "fraud_file" | "letter_template";
  title: string;
  customer_cleared: boolean;
  text: string | null;
};

export type CaseRow = {
  id: string;
  opened_on: string;
  run_id: string | null;
};

export type CaseRun = {
  id: string;
  status: "running" | "waiting" | "stopped" | "needs_human" | "done" | "failed";
  created_at: string;
};

export type Complaint = {
  body: string;
  received_on: string;
  confirmed_type: "transfer_scam" | "account_fees" | "card_disputes" | "other" | null;
  confirmed_event_date: string | null;
  confirmed_by: string | null;
  confirmed_at: string | null;
};

export type Decision = {
  decision: "approve" | "reject";
};

export type Draft = {
  draft_id: string;
  version: number;
  body: string;
  sha256: string;
};

export type Facts = {
  complaint_type: "transfer_scam" | "account_fees" | "card_disputes" | "other";
  event_date: string;
};

export type HTTPValidationError = {
  detail?: ValidationError[];
};

export type Health = {
  status: "ok";
  model: string;
};

export type Me = {
  id: string;
  handle: string;
  name: string;
  groups: string[];
};

export type Problem = {
  detail: string;
  code?: string | null;
  run_id?: string | null;
  rule?: string | null;
  decision?: string | null;
};

export type ProposedFacts = {
  complaint_type: "transfer_scam" | "account_fees" | "card_disputes" | "other" | null;
  event_date: string | null;
};

export type Question = {
  question: string;
  as_of: string;
  mode?: "pipeline" | "agent";
};

export type QuestionView = {
  run_id: string;
  status: "running" | "waiting" | "stopped" | "needs_human" | "done" | "failed";
  outcome: "answered" | "abstained" | "queued" | "needs_human" | null;
  waiting_for: "confirm_facts" | "approve" | null;
  verify_result: string | null;
  stop_code: string | null;
  in_progress: boolean;
  answer: Answer | null;
};

export type Ready = {
  status: "ready";
};

export type RunStatusView = {
  run_id: string;
  status: "running" | "waiting" | "stopped" | "needs_human" | "done" | "failed";
  outcome: "answered" | "abstained" | "queued" | "needs_human" | null;
  waiting_for: "confirm_facts" | "approve" | null;
  verify_result: string | null;
  stop_code: string | null;
  in_progress: boolean;
  case_id: string | null;
  your_decision: "approve" | "reject" | null;
  letter_status: "queued" | "sending" | "sent" | "held" | "failed" | null;
};

export type RunView = {
  run_id: string;
  status: "running" | "waiting" | "stopped" | "needs_human" | "done" | "failed";
  outcome: "answered" | "abstained" | "queued" | "needs_human" | null;
  waiting_for: "confirm_facts" | "approve" | null;
  verify_result: string | null;
  stop_code: string | null;
  in_progress: boolean;
};

export type SessionRef = {
  session_id: string;
};

export type SessionStarted = {
  session_id: string;
  expires_in: number;
};

export type SessionsEnded = {
  ended: number;
};

export type Source = {
  document_id: string;
  title: string;
};

export type StartComplaint = {
  case_id: string;
};

export type ValidationError = {
  loc: (string | number)[];
  msg: string;
  type: string;
  input?: unknown;
  ctx?: Record<string, unknown>;
};
