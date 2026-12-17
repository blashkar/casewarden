const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Ids from forms and URLs become path segments of calls to the agent service. Anything but a UUID is refused,
 * so a value like "../questions" can never change which endpoint is called. */
export function uuidOrThrow(value: unknown): string {
  if (typeof value !== "string" || !UUID.test(value)) throw new Error("invalid id");
  return value.toLowerCase();
}

export function casePath(caseId: unknown): string {
  return `/cases/${encodeURIComponent(uuidOrThrow(caseId))}`;
}

export function runPath(runId: unknown, rest: "" | "facts" | "draft" | "decision" | "retry" | "handoff"): string {
  const base = `/runs/${encodeURIComponent(uuidOrThrow(runId))}`;
  return rest ? `${base}/${rest}` : base;
}
