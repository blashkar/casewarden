import { redirect } from "next/navigation";
import { agent, AgentError } from "@/lib/agent";
import { casePath, uuidOrThrow } from "@/lib/ids";
import { currentUser } from "@/lib/session";
import type { CaseDetail } from "@/lib/types";
import { startComplaint } from "../../actions";
import { forDisplay } from "@/lib/display";
import { formatDate, OVERLOADED, RUN_STATUS } from "@/lib/labels";
import { Complaint } from "../../complaint";

export const dynamic = "force-dynamic";

/** Statuses of a complaint run that is still open: the case can have only one. */
const OPEN_RUN = new Set(["running", "waiting", "stopped"]);


export default async function Case({
  params,
  searchParams,
}: {
  params: Promise<{ caseId: string }>;
  searchParams: Promise<{ busy?: string; limited?: string; overloaded?: string }>;
}) {
  const { busy, limited, overloaded } = await searchParams;
  const user = await currentUser();
  if (!user) redirect("/");
  let detail: CaseDetail;
  try {
    detail = await agent<CaseDetail>(user, casePath(uuidOrThrow((await params).caseId)));
  } catch (e) {
    if (e instanceof Error && (e.message === "invalid id" || (e instanceof AgentError && e.status === 404))) {
      return (
        <section>
          <h1>Not found</h1>
          <p className="muted">This case does not exist or you may not see it.</p>
        </section>
      );
    }
    throw e;
  }
  const openRun = detail.runs.find((r) => OPEN_RUN.has(r.status));
  return (
    <>
      <section>
        <h1>Complaint from {detail.customer ?? "a customer"}</h1>
        <p className="muted">Case opened {formatDate(detail.opened_on)}</p>
        <Complaint detail={detail} />
        {busy && <p>The service is busy; try again in a moment. Nothing was changed.</p>}
        {limited && <p>You are making requests faster than allowed; wait a minute and try again.</p>}
        {overloaded && <p>{OVERLOADED}</p>}
        {openRun ? (
          <p>
            <a href={`/runs/${openRun.id}`}>Continue the open run</a>
            <span className="muted"> A case has one reply in progress at a time.</span>
          </p>
        ) : (
          <form action={startComplaint}>
            <input type="hidden" name="case_id" value={detail.id} />
            <button>Draft a reply</button>
          </form>
        )}
      </section>
      <section>
        <h2>Case documents you may read</h2>
        {detail.documents.length === 0 && <p className="muted">None.</p>}
        {detail.documents.map((d) => (
          <div key={d.id}>
            <h3>{d.title}</h3>
            {!d.customer_cleared && <p className="muted">Not for customers: never quoted in a letter.</p>}
            {d.text && <pre>{forDisplay(d.text)}</pre>}
          </div>
        ))}
      </section>
      <section>
        <h2>Runs</h2>
        {detail.runs.length === 0 && <p className="muted">None yet.</p>}
        <ul>
          {detail.runs.map((r) => (
            <li key={r.id}>
              <a href={`/runs/${r.id}`}>
                Run started <span data-dynamic>{r.created_at.slice(0, 16).replace("T", " ")}</span>
              </a>{" "}
              ({RUN_STATUS[r.status] ?? r.status})
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
