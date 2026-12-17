import { expect, test } from "@playwright/test";
import { CASES, closeOpenRuns, draftReply, openCase, signIn, watchConsole } from "./helpers";

test("officer: case list, complaint, confirm against it, draft, and refused self-approval", async ({ page }) => {
  const problems = watchConsole(page);
  await signIn(page, "Sam Okafor");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Sam Okafor");

  await closeOpenRuns(CASES.maria);
  await openCase(page, CASES.maria);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Complaint from Maria Chen");
  await expect(page.getByTestId("complaint-text")).toContainText("I sent $2,400 by instant transfer on 2026-09-12");
  await expect(page.getByText("Call notes", { exact: false }).first()).toBeVisible();

  await page.getByRole("button", { name: "Draft a reply" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for the officer to confirm the facts");
  await expect(page.getByTestId("complaint-text")).toContainText("2026-09-12");
  await expect(page.getByLabel("Complaint type")).toHaveValue("transfer_scam");
  await expect(page.getByLabel("Incident date")).toHaveValue("2026-09-12");
  await page.getByRole("button", { name: "Confirm and draft" }).click();

  await expect(page.getByTestId("run-status")).toHaveText("Waiting for a manager's approval");
  await expect(page.locator("pre")).toContainText("up to $2,500 per incident");
  await page.getByRole("button", { name: "Approve and queue" }).click();
  await expect(page.getByText("Refused by the database: the author may not approve their own draft")).toBeVisible();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for a manager's approval");
  expect(problems).toEqual([]);
});

test("a case with an open run offers to continue it, not to start another", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  const run = await draftReply(page, CASES.maria);
  await openCase(page, CASES.maria);
  await expect(page.getByRole("button", { name: "Draft a reply" })).toHaveCount(0);
  await page.getByRole("link", { name: "Continue the open run" }).click();
  await expect(page).toHaveURL(run);
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for a manager's approval");
});
