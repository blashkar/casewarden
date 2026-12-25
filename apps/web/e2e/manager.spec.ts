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
  await expect(page.getByRole("button", { name: "Approve and queue" })).toHaveCount(0);
  // The stack's dispatcher claims it and hands it to the local demo sender; the status follows the letter without
  // a reload, from queued (if the page renders before the dispatcher's next pass) to sent.
  await expect(page.getByTestId("run-status")).toHaveText(
    "Letter sent (local demo: written to a file, not delivered)",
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
