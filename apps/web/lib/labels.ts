/** How enums and dates read on the page. Values sent to the agent service stay as they are. */
export const COMPLAINT_TYPES: Record<string, string> = {
  transfer_scam: "Instant transfer scam",
  account_fees: "Account fees",
  card_disputes: "Card dispute",
  other: "Other",
};

export const RUN_STATUS: Record<string, string> = {
  running: "Running",
  waiting: "Waiting",
  stopped: "Stopped",
  needs_human: "With a person",
  done: "Done",
  failed: "Failed",
};

/** The run's status once its letter is approved: where the dispatcher has got with it, and, when it was not sent,
 * what the user can do. In the local stack the sender is a demo: nothing leaves. */
export const LETTER_STATUS: Record<string, string> = {
  queued: "Approved and queued for sending",
  sending: "Approved; the letter is being sent",
  sent: "Letter sent (local demo: written to a file, not delivered)",
  held:
    "Letter not sent: after approval a source lost its clearance or the facts changed. Start a new reply from the case to draft it again.",
  failed: "Letter not sent: sending failed several times. Start a new reply from the case to try again.",
};

/** Letters the dispatcher has not finished with yet. */
export const LETTER_PENDING = new Set(["queued", "sending"]);

/** The service had no connection free for the request. Part of it may already have been saved, so this never says
 * that nothing changed. */
export const OVERLOADED = "The service is overloaded; reload the page to see what was saved, then try again if needed.";

/** The agent service's limits on a question (services/agent/src/casewarden/limits.py; a guard test keeps them
 * equal). */
export const QUESTION_MIN = 3;
export const QUESTION_MAX = 2000;

/** What the ask form says when the agent service refuses a question for a reason the asker can wait out. */
export const ASK_REFUSALS: Record<string, string> = {
  still_working: "This question is still being answered; ask again in a moment.",
  rate_limited: "You are asking faster than allowed; wait a minute and ask again.",
  at_capacity:
    "The service is answering as many questions as it can; ask again in a few seconds. Your question was not recorded.",
  own_questions_under_way:
    "Your other questions are still being answered; ask this one when one of them has finished. It was not recorded.",
  pool_exhausted: OVERLOADED,
  invalid_input: `A question must be ${QUESTION_MIN} to ${QUESTION_MAX} characters, not counting spaces around it. It was not recorded.`,
};

/** "2026-09-20" → "20 September 2026", independent of the server's locale and time zone. */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
}
