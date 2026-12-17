/** While a step of a run is under way in the background (docs/adr/0009-time-budgets.md), the run page re-renders
 * from the server after 1, 1, 2, 2 and 4 seconds, then every 8, until the run pauses, stops or ends: most steps
 * end within seconds, and a long one is not polled hard. */
const SCHEDULE = [1, 1, 2, 2, 4];

export function pollSeconds(attempt: number): number {
  return SCHEDULE[Math.max(0, Math.floor(attempt))] ?? 8;
}
