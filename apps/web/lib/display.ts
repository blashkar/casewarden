/** Every synthetic document carries a unique leak-test marker ("Record marker amber-anchor-1234."). The leak tests
 * look for it in what the services return; people reading the app do not need it, so it is removed for display. */
const MARKER = /\s*Record marker [a-z]+-[a-z]+-\d{4}\.?/g;

export function forDisplay(text: string): string {
  return text.replace(MARKER, "").replace(/\n{3,}/g, "\n\n").trim();
}
