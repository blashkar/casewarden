/** While a step of a run is under way in the background (docs/adr/0009-time-budgets.md), the run page re-renders
 * from the server after 1, 2 and 4 seconds, then every 8, until the run pauses, stops or ends. */
export function pollSeconds(attempt: number): number {
  return Math.min(2 ** Math.max(0, Math.floor(attempt)), 8);
}
