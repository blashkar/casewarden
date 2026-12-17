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

/** "2026-09-20" → "20 September 2026", independent of the server's locale and time zone. */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(`${iso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
}
