import { expect, test } from "@playwright/test";
import { ask, CASES, closeOpenRuns, draftReply, expectAccessible, openCase, signIn } from "./helpers";

test("sign-in page is accessible and works from the keyboard alone", async ({ page }) => {
  await page.goto("/");
  await expectAccessible(page);
  await page.getByLabel("Demo user (synthetic)").focus();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Sign in" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
});

test("home, answer, case and run pages are accessible", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await expectAccessible(page);
  await ask(page, "What is the most the bank reimburses for a single instant transfer scam?");
  await expectAccessible(page);
  await closeOpenRuns(CASES.maria);
  await openCase(page, CASES.maria);
  await expectAccessible(page);
  await page.getByRole("button", { name: "Draft a reply" }).click();
  await expect(page.getByTestId("run-status")).toBeVisible();
  await expectAccessible(page);
  await page.getByRole("button", { name: "Confirm and draft" }).click();
  await expect(page.locator("pre")).toBeVisible();
  await expectAccessible(page);
});

test("a question can be asked from the keyboard alone", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await page.getByLabel("Question").focus();
  await page.keyboard.type("How much is the overdraft fee per item?");
  // Tab forward (a date input takes several stops) until the Ask button has focus, within a bound.
  const askButton = page.getByRole("button", { name: "Ask" });
  for (let i = 0; i < 10 && !(await askButton.evaluate((el) => el === document.activeElement)); i++) {
    await page.keyboard.press("Tab");
  }
  await expect(askButton).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/Verified quotes|do not answer/)).toBeVisible();
});

test("a draft can be approved from the keyboard alone", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  const run = await draftReply(page, CASES.maria);
  await signIn(page, "Priya Natarajan");
  await page.goto(run);
  await page.getByRole("button", { name: "Approve and queue" }).focus();
  await page.keyboard.press("Enter");
  // Queued, or already sent by the stack's dispatcher.
  await expect(page.getByTestId("run-status")).toHaveText(
    /^(Approved and queued for sending|Approved; the letter is being sent|Letter sent \(local demo: .*\))$/,
  );
});
