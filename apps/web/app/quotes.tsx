import { forDisplay } from "@/lib/display";
import type { Answer } from "@/lib/types";

/** Document text is untrusted: rendered as React text nodes only, never as HTML or markdown. */
export function Quotes({ answer }: { answer: Answer }) {
  return (
    <div>
      <p className="muted">Verified quotes:</p>
      {answer.quotes.map((q, i) => (
        <blockquote key={i}>{forDisplay(q)}</blockquote>
      ))}
      <p className="muted">Sources: {answer.sources.map((s) => s.title).join(", ")}</p>
      <p className="muted">Model summary (not verified): {answer.summary}</p>
    </div>
  );
}
