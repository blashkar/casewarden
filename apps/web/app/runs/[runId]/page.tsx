import { redirect } from "next/navigation";
import { agent, AgentError } from "@/lib/agent";
import { casePath, runPath, uuidOrThrow } from "@/lib/ids";
import { COMPLAINT_TYPES, LETTER_PENDING, LETTER_STATUS, OVERLOADED, RUN_STATUS } from "@/lib/labels";
import { currentUser } from "@/lib/session";
import type { CaseDetail, Draft, Facts, RunStatus } from "@/lib/types";
import { Complaint } from "../../complaint";
import { Follow } from "./follow";

const STATUS: Record<string, string> = {
  confirm_facts: "Waiting for the officer to confirm the facts",
  approve: "Waiting for a manager's approval",
  queued: "Approved and queued for sending",
  needs_human: "Handed to a person: the letter could not be completed automatically",
};
import { confirmFacts, decide, handRunToPerson, retryRun } from "../../actions";

export const dynamic = "force-dynamic";

/** Answers that mean a step of the run is still under way, not that anything was refused. */
const WORKING = new Set(["run_busy", "still_working"]);


export default async function Run({
  params,
  searchParams,
}: {
  params: Promise<{ runId: string }>;
  searchParams: Promise<{ refused?: string }>;
}) {
  const user = await currentUser();
  if (!user) redirect("/");
  const { runId: raw } = await params;
  let runId: string;
  try {
    runId = uuidOrThrow(raw);
  } catch {
    return <section><h1>Not found</h1></section>;
  }
  const { refused } = await searchParams;
  let draft: Draft | null = null;
  let facts: Facts | null = null;
  let run: RunStatus;
  let detail: CaseDetail | null = null;
  try {
    run = await agent<RunStatus>(user, runPath(runId, ""));
    if (run.case_id) detail = await agent<CaseDetail>(user, casePath(run.case_id));
    facts = await agent<Facts>(user, runPath(runId, "facts"));
    draft = await agent<Draft>(user, runPath(runId, "draft")).catch((e) => {
      if (e instanceof AgentError && e.status === 404) return null;
      throw e;
    });
  } catch (e) {
    if (e instanceof AgentError && e.status === 404) {
      return <section><h1>Not found</h1><p className="muted">This run does not exist or you may not see it.</p></section>;
    }
    throw e;
  }
  const status = run.in_progress
    ? "Working on this step…"
    : run.status === "stopped"
      ? `Stopped: a step could not finish (${run.stop_code ?? "unknown"})`
      : run.status === "needs_human" && run.outcome !== "needs_human"
        ? "Handed to a person"
        : (STATUS[run.waiting_for ?? run.outcome ?? ""] ?? RUN_STATUS[run.status] ?? run.status);
  // Between pauses with no step under way: stopped on an error, or running when its step's process ended.
  const retryable = (run.status === "stopped" || run.status === "running") && !run.waiting_for && !run.in_progress;
  return (
    <>
      {/* Also while the dispatcher has the letter, so the page shows it sent without a reload. */}
      {(run.in_progress || LETTER_PENDING.has(run.letter_status ?? "")) && <Follow />}
      <section>
        <h1>Complaint run</h1>
        <p data-testid="run-status" role="status">{status}</p>
        {run.letter_status && (
          <p data-testid="letter-status">Letter: {LETTER_STATUS[run.letter_status] ?? run.letter_status}</p>
        )}
        {run.case_id && <a href={`/cases/${run.case_id}`}>Open the case</a>}
      </section>
      {refused && WORKING.has(refused) && <section>This run is still working; refresh in a moment.</section>}
      {refused === "at_capacity" && <section>The service is busy; try again in a moment. Nothing was changed.</section>}
      {refused === "rate_limited" && (
        <section>You are making requests faster than allowed; wait a minute and try again. Nothing was changed.</section>
      )}
      {refused === "already_decided" && (
        <section>You have already decided on this draft; that decision stands. Nothing was changed.</section>
      )}
      {refused === "pool_exhausted" && <section>{OVERLOADED}</section>}
      {refused &&
        !WORKING.has(refused) &&
        !["at_capacity", "already_decided", "rate_limited", "pool_exhausted"].includes(refused) && (
        <section className="bad">Refused by the database: {refused}</section>
      )}
      {retryable && (
        <section>
          <h2>Retry the run</h2>
          <p className="muted">
            The run continues from its last completed step, as you. Steps already done are not repeated. If it keeps
            stopping, hand it to a person: the run closes and the case can start a new reply.
          </p>
          <form className="row">
            <input type="hidden" name="run_id" value={runId} />
            <button formAction={retryRun}>Retry</button>
            <button formAction={handRunToPerson} className="secondary">Hand to a person</button>
          </form>
        </section>
      )}
      {!draft && run.waiting_for === "confirm_facts" && (
        <section>
          <h2>Confirm the facts</h2>
          <p className="muted">
            The model proposed the type and date below from this complaint. Check them against it: the letter will
            quote the policy in force on the date you confirm.
          </p>
          {detail && <Complaint detail={detail} />}
          <form action={confirmFacts}>
            <input type="hidden" name="run_id" value={runId} />
            <div className="row">
              <div>
                <label htmlFor="complaint_type">Complaint type</label>
                <select id="complaint_type" name="complaint_type" defaultValue={facts?.complaint_type ?? "other"}>
                  {Object.entries(COMPLAINT_TYPES).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="event_date">Incident date</label>
                <input id="event_date" name="event_date" type="date" required defaultValue={facts?.event_date ?? ""} />
              </div>
            </div>
            <button>Confirm and draft</button>
          </form>
          <HandOff runId={runId} />
        </section>
      )}
      {draft && (
        <section>
          <h2>Draft letter, version {draft.version}</h2>
          <pre>{draft.body}</pre>
          <p className="muted">Hash <span data-dynamic>{draft.sha256.slice(0, 12)}</span>. A manager who is not the author approves this exact text.</p>
          {run.waiting_for === "approve" && !run.your_decision && <form action={decide} className="row">
            <input type="hidden" name="run_id" value={runId} />
            <button name="decision" value="approve">Approve and queue</button>
            <button name="decision" value="reject" className="secondary">Reject</button>
          </form>}
          {run.waiting_for === "approve" && run.your_decision && (
            <form action={decide}>
              <p>
                You {run.your_decision === "approve" ? "approved" : "rejected"} this draft; the run had not continued.
              </p>
              <input type="hidden" name="run_id" value={runId} />
              <button name="decision" value={run.your_decision}>Continue</button>
            </form>
          )}
          {run.waiting_for && <HandOff runId={runId} />}
        </section>
      )}
    </>
  );
}

/** Abandon a paused run: it closes, a person takes over, and the case can start a new reply. */
function HandOff({ runId }: { runId: string }) {
  return (
    <form action={handRunToPerson}>
      <input type="hidden" name="run_id" value={runId} />
      <p className="muted">Not going ahead with this reply? Close the run and hand the case to a person.</p>
      <button className="secondary">Hand to a person</button>
    </form>
  );
}
