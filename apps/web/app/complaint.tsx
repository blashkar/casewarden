import { COMPLAINT_TYPES, formatDate } from "@/lib/labels";
import type { CaseDetail } from "@/lib/types";

/** The customer's complaint as received. Untrusted text: rendered as React text only. */
export function Complaint({ detail }: { detail: CaseDetail }) {
  if (!detail.complaint) return <p className="muted">No complaint on this case.</p>;
  const k = detail.complaint;
  return (
    <div>
      <p className="muted">
        From {detail.customer ?? "the customer"}, received {formatDate(k.received_on)}
      </p>
      <blockquote data-testid="complaint-text">{k.body}</blockquote>
      {k.confirmed_type && (
        <p className="muted">
          Confirmed: {COMPLAINT_TYPES[k.confirmed_type] ?? k.confirmed_type}, incident on{" "}
          {formatDate(k.confirmed_event_date)}
          {k.confirmed_by ? `, by ${k.confirmed_by}` : ""}
        </p>
      )}
    </div>
  );
}
