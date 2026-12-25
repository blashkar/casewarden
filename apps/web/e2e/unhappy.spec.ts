import { expect, test } from "@playwright/test";
import {
  ask,
  CASES,
  closeOpenRuns,
  draftReply,
  expiredSession,
  openCase,
  signIn,
  sql,
  watchConsole,
} from "./helpers";

test("a question nothing answers says so, instead of an empty box", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await ask(page, "What is the bank's policy on cryptocurrency custody accounts?");
  await expect(page.getByText("The documents you may read do not answer this.")).toBeVisible();
});

test("an agent outage shows a friendly error, not a stack trace", async ({ page }) => {
  const down = process.env.CW_WEB_DOWN_URL ?? "http://127.0.0.1:3001";
  await signIn(page, "Sam Okafor", down, false);
  // The page's own alert, inside <main>; Next.js's route announcer, outside it, also has the alert role.
  await expect(page.locator("main").getByRole("alert")).toContainText(
    "The casewarden service is not reachable right now",
  );
  await expect(page.locator("body")).not.toContainText(/Error:|at .*\(|ECONNREFUSED|stack/);
});

test("an expired session goes back to sign-in", async ({ page, context, baseURL }) => {
  const [sam] = await sql<{ id: string }>("SELECT id FROM app.users WHERE handle = 'sam'");
  await context.addCookies([{ name: "cw_session", value: await expiredSession(sam!.id), url: baseURL! }]);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

test("a tampered session goes back to sign-in", async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: "cw_session", value: "not-a-token", url: baseURL! }]);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});

for (const path of [
  "/runs/00000000-0000-0000-0000-000000000000",
  "/runs/..%2Fquestions",
  "/cases/00000000-0000-0000-0000-000000000000",
  "/cases/x%2F..%2F..%2Fme",
]) {
  test(`unknown or malformed id ${path} is Not found`, async ({ page }) => {
    const problems = watchConsole(page);
    await signIn(page, "Sam Okafor");
    await page.goto(path);
    await expect(page.getByRole("heading", { name: "Not found" })).toBeVisible();
    expect(problems.filter((p) => !p.includes("404"))).toEqual([]);
  });
}

test("facts corrected after drafting stop the letter; a person takes over", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  const run = await draftReply(page, CASES.maria);
  await sql(
    "UPDATE app.complaints SET confirmed_event_date = '2026-07-02' WHERE case_id = (SELECT id FROM app.cases WHERE opened_on = '2026-09-20')",
  );
  await signIn(page, "Priya Natarajan");
  await page.goto(run);
  await page.getByRole("button", { name: "Approve and queue" }).click();
  await expect(page.getByTestId("run-status")).toHaveText(
    "Handed to a person: the letter could not be completed automatically",
  );
});

test("a step that fails stops the run, which can be retried from where it stopped", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await closeOpenRuns(CASES.maria);
  await openCase(page, CASES.maria);
  await page.getByRole("button", { name: "Draft a reply" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for the officer to confirm the facts");
  await sql("REVOKE INSERT ON app.drafts FROM cw_app");
  try {
    await page.getByRole("button", { name: "Confirm and draft" }).click();
    await expect(page.getByTestId("run-status")).toHaveText("Stopped: a step could not finish (forbidden)");
  } finally {
    await sql("GRANT INSERT ON app.drafts TO cw_app");
  }
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for a manager's approval");
  await expect(page.getByRole("button", { name: "Retry" })).toHaveCount(0);
});

test("a run that keeps stopping can be handed to a person, and the case starts a new reply", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await closeOpenRuns(CASES.maria);
  await openCase(page, CASES.maria);
  await page.getByRole("button", { name: "Draft a reply" }).click();
  await sql("REVOKE INSERT ON app.drafts FROM cw_app");
  try {
    await page.getByRole("button", { name: "Confirm and draft" }).click();
    await expect(page.getByTestId("run-status")).toHaveText("Stopped: a step could not finish (forbidden)");
  } finally {
    await sql("GRANT INSERT ON app.drafts TO cw_app");
  }
  await page.getByRole("button", { name: "Hand to a person" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Handed to a person");
  await expect(page.getByRole("button", { name: "Retry" })).toHaveCount(0);
  await openCase(page, CASES.maria);
  await expect(page.getByRole("button", { name: "Draft a reply" })).toBeVisible();
});

test("an officer can abandon a draft waiting for approval", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  const run = await draftReply(page, CASES.maria);
  await page.getByRole("button", { name: "Hand to a person" }).click();
  await expect(page).toHaveURL(run);
  await expect(page.getByTestId("run-status")).toHaveText("Handed to a person");
  await signIn(page, "Priya Natarajan");
  await page.goto(run);
  await expect(page.getByRole("button", { name: "Approve and queue" })).toHaveCount(0);
});
