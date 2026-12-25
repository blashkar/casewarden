"use client";

import { useActionState } from "react";
import { ask, type AskState } from "./actions";
import { QUESTION_MAX, QUESTION_MIN } from "@/lib/labels";
import { Quotes } from "./quotes";

/** `today` (YYYY-MM-DD, from the server) is the as-of date until the user picks another. */
export function AskForm({ today }: { today: string }) {
  const [state, action, pending] = useActionState<AskState, FormData>(ask, {});
  return (
    <section>
      <h2>Ask about policy</h2>
      <form action={action}>
        <label htmlFor="question">Question</label>
        <textarea id="question" name="question" rows={2} required minLength={QUESTION_MIN} maxLength={QUESTION_MAX} />
        <div className="row">
          <div>
            <label htmlFor="as_of">As of</label>
            <input id="as_of" name="as_of" type="date" required defaultValue={today} />
          </div>
          <div>
            <label htmlFor="mode">Mode</label>
            <select id="mode" name="mode" defaultValue="pipeline">
              <option value="pipeline">Retrieve, then answer</option>
              <option value="agent">Agent (searches as needed)</option>
            </select>
          </div>
        </div>
        <button disabled={pending}>{pending ? "Asking…" : "Ask"}</button>
      </form>
      {state.error && <p className="bad">Refused: {state.error}</p>}
      {state.note && <p>{state.note}</p>}
      {state.view && !state.answer && (
        <p className="muted">No verified answer ({state.view.outcome}); a person needs to look at this.</p>
      )}
      {state.answer && state.answer.abstained && <p>The documents you may read do not answer this.</p>}
      {state.answer && !state.answer.abstained && <Quotes answer={state.answer} />}
    </section>
  );
}
