import { expect, test } from "@playwright/test";
import { CASES, DB_DATES, openCase, signIn, sql, watchConsole } from "./helpers";

const PAYLOAD = `<img src=x onerror="window.__pwned=1"><script>window.__pwned=2</script>"><svg onload="window.__pwned=3">`;

test("every page carries a CSP with a fresh nonce", async ({ request }) => {
  const a = (await request.get("/")).headers()["content-security-policy"] ?? "";
  const b = (await request.get("/")).headers()["content-security-policy"] ?? "";
  const nonce = (csp: string) => /'nonce-([^']+)'/.exec(csp)?.[1];
  expect(a).toContain("frame-ancestors 'none'");
  expect(nonce(a)).toBeTruthy();
  expect(nonce(a)).not.toBe(nonce(b));
});

test("hostile text in a complaint and in call notes renders inertly through the whole stack", async ({ page }) => {
  await sql(
    "UPDATE app.complaints SET body = body || ' ' || $1 WHERE case_id = (SELECT id FROM app.cases WHERE opened_on = $2)",
    [PAYLOAD, DB_DATES.lee],
  );
  await sql(
    `UPDATE app.chunks SET text = text || ' ' || $1 WHERE document_id IN
       (SELECT d.id FROM app.documents d JOIN app.cases c ON c.id = d.case_id
        WHERE d.kind = 'call_notes' AND c.opened_on = $2)`,
    [PAYLOAD, DB_DATES.lee],
  );
  const problems = watchConsole(page);
  await signIn(page, "Sam Okafor");
  await openCase(page, CASES.lee);
  await expect(page.getByTestId("complaint-text")).toContainText('<img src=x onerror="window.__pwned=1">');
  expect(await page.evaluate(() => (window as unknown as { __pwned?: number }).__pwned)).toBeUndefined();
  await expect(page.locator("main img, main svg, main script")).toHaveCount(0);
  expect(problems).toEqual([]);
});
