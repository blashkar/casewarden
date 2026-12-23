import AxeBuilder from "@axe-core/playwright";
import { expect, type Page } from "@playwright/test";
import { SignJWT } from "jose";
import pg from "pg";

/** Every page must load without console errors, page errors or CSP violations. */
export function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" || /Content Security Policy|Refused to (execute|load|apply)/i.test(m.text())) {
      problems.push(m.text());
    }
  });
  page.on("pageerror", (e) => problems.push(e.message));
  page.on("dialog", (d) => {
    problems.push(`dialog: ${d.message()}`);
    void d.dismiss();
  });
  return problems;
}

export async function signIn(page: Page, name: string, base = "", waitForHome = true) {
  await page.goto(`${base}/`);
  if (await page.getByRole("button", { name: "Sign out" }).isVisible()) {
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  }
  const value = await page.locator("option", { hasText: name }).getAttribute("value");
  await page.getByLabel("Demo user (synthetic)").selectOption(value ?? "");
  await page.getByRole("button", { name: "Sign in" }).click();
  // Wait for the redirect to land with the session set, so the next navigation is signed in.
  if (waitForHome) await expect(page.getByRole("heading", { level: 1 })).toHaveText(name);
}

/** A case has one open complaint run at a time. Tests that start a run first hand any earlier open run on the
 * case to a person, as an officer would before starting again. */
export async function closeOpenRuns(opened: string) {
  await sql(
    `UPDATE app.runs SET status = 'needs_human', stop_code = NULL
     WHERE workflow = 'complaint' AND status IN ('running', 'waiting', 'stopped')
       AND case_id = (SELECT id FROM app.cases WHERE opened_on = $1)`,
    [opened],
  );
}

export async function openCase(page: Page, opened: string) {
  await page.goto("/");
  await page.getByRole("link", { name: `Case opened ${opened}` }).click();
}

/** Start a run on the case page and confirm the facts the model proposed. Returns the run page URL. */
export async function draftReply(page: Page, opened: string): Promise<string> {
  await closeOpenRuns(opened);
  await openCase(page, opened);
  await page.getByRole("button", { name: "Draft a reply" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for the officer to confirm the facts");
  await page.getByRole("button", { name: "Confirm and draft" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for a manager's approval");
  return page.url();
}

export async function ask(page: Page, question: string, asOf = "2026-09-12") {
  await page.getByLabel("Question").fill(question);
  await page.getByLabel("As of").fill(asOf);
  await page.getByRole("button", { name: "Ask" }).click();
  // The button reads "Asking…" while the question runs; wait for a result of some kind.
  await expect(page.getByText(/Verified quotes|do not answer|No verified answer|Refused/)).toBeVisible();
}

/** Accessibility: no serious or critical axe violations. */
export async function expectAccessible(page: Page) {
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(bad.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

/** Direct database access for setting up unhappy paths (as the admin; test stack only). */
export async function sql<T extends pg.QueryResultRow = pg.QueryResultRow>(text: string, params: unknown[] = []) {
  const client = new pg.Client({
    host: process.env.CW_E2E_DB_HOST ?? "127.0.0.1",
    port: Number(process.env.CW_E2E_DB_PORT ?? 55432),
    database: "casewarden",
    user: "postgres",
    password: process.env.POSTGRES_PASSWORD,
  });
  await client.connect();
  try {
    return (await client.query<T>(text, params)).rows;
  } finally {
    await client.end();
  }
}

export async function expiredSession(userId: string): Promise<string> {
  const secret = new TextEncoder().encode(process.env.CW_WEB_SESSION_SECRET ?? "");
  const past = Math.floor(Date.now() / 1000) - 9 * 3600;
  return new SignJWT({ sid: "A".repeat(43) })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(userId)
    .setAudience("casewarden-web")
    .setIssuedAt(past)
    .setExpirationTime(past + 3600)
    .sign(secret);
}

export const CUSTOMERS = ["Maria Chen", "Jon Bakker", "Aisha Rahman", "Lee Novak", "Rosa Delgado"];
/** Cases by the date they were opened, as the pages show it; DB_DATES has the same dates as stored. */
export const CASES = {
  maria: "20 September 2026",
  jon: "3 May 2026",
  aisha: "14 October 2026",
  lee: "10 March 2026",
  rosa: "4 November 2026",
};
export const DB_DATES: Record<keyof typeof CASES, string> = {
  maria: "2026-09-20",
  jon: "2026-05-03",
  aisha: "2026-10-14",
  lee: "2026-03-10",
  rosa: "2026-11-04",
};
