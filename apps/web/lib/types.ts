/** Response shapes of the agent service (services/agent/src/casewarden/api.py). */
export type RunView = {
  run_id: string;
  status: "running" | "waiting" | "stopped" | "needs_human" | "done" | "failed";
  outcome: "answered" | "abstained" | "queued" | "needs_human" | null;
  waiting_for: "confirm_facts" | "approve" | null;
  verify_result: string | null;
  stop_code: string | null;
};

export type Answer = {
  abstained: boolean;
  quotes: string[];
  sources: { document_id: string; title: string }[];
  summary: string;
  summary_verified: false;
};

export type Me = { id: string; handle: string; name: string; groups: string[] };
export type CaseRow = { id: string; opened_on: string; run_id: string | null };
export type Facts = { complaint_type: string | null; event_date: string | null };
export type Draft = { draft_id: string; version: number; body: string; sha256: string };
export type RunStatus = RunView & { case_id: string | null };
export type CaseDetail = {
  id: string;
  opened_on: string;
  customer: string | null;
  complaint: {
    body: string;
    received_on: string;
    confirmed_type: string | null;
    confirmed_event_date: string | null;
    confirmed_by: string | null;
    confirmed_at: string | null;
  } | null;
  documents: { id: string; kind: string; title: string; customer_cleared: boolean; text: string | null }[];
  runs: { id: string; status: string; created_at: string }[];
};
