import { expect, test } from "@playwright/test";
import { CASES, draftReply, signIn, watchConsole } from "./helpers";

test("manager: reads the draft and approves it; it is queued, and the dispatcher sends it", async ({ page }) => {
  const problems = watchConsole(page);
  await signIn(page, "Sam Okafor");
  const run = await draftReply(page, CASES.maria);
  await signIn(page, "Priya Natarajan");
  await page.goto(run);
  await expect(page.locator("pre")).toContainText("Our policy in force on that date says");
  await page.getByRole("button", { name: "Approve and queue" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Approved and queued for sending");
  await expect(page.getByRole("button", { name: "Approve and queue" })).toHaveCount(0);
  // The stack's dispatcher claims it and hands it to the local demo sender; the page follows it without a reload.
  await expect(page.getByTestId("letter-status")).toHaveText(
    "Letter: Sent (local demo: written to a file, not delivered)",
    { timeout: 30_000 },
  );
  expect(problems).toEqual([]);
});

test("manager: rejects a draft; a person takes over", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  const run = await draftReply(page, CASES.maria);
  await signIn(page, "Tom Lindqvist");
  await page.goto(run);
  await page.getByRole("button", { name: "Reject" }).click();
  await expect(page.getByTestId("run-status")).toHaveText(
    "Handed to a person: the letter could not be completed automatically",
  );
});
