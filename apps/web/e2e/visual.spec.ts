import { expect, test, type Page } from "@playwright/test";
import { ask, CASES, closeOpenRuns, openCase, signIn } from "./helpers";

/** Screenshots compared with committed baselines, rendered in the pinned Playwright image (make e2e-update to
 * accept a deliberate change). Text that changes from run to run is masked. Fonts are fixed by the image, so the
 * pixel tolerance is small, and each page's key text is also asserted, so a change of wording fails as text rather
 * than hiding under the pixel tolerance. */
function shot(page: Page, name: string) {
  return expect(page).toHaveScreenshot(`${name}.png`, {
    fullPage: true,
    mask: [page.locator("[data-dynamic]")],
    maxDiffPixelRatio: 0.002,
  });
}

test("sign-in", async ({ page }) => {
  await page.goto("/");
  await shot(page, "sign-in");
});

test("home and an answer", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await expect(page.getByRole("heading", { name: "Complaint cases you can see" })).toBeVisible();
  // The as-of date defaults to today; a fixed date keeps the screenshot the same from day to day.
  await expect(page.getByLabel("As of")).toHaveValue(new Date().toISOString().slice(0, 10));
  await page.getByLabel("As of").fill("2026-09-12");
  await page.getByLabel("As of").blur(); // no focus ring in the screenshot
  await shot(page, "home");
  await ask(page, "What is the most the bank reimburses for a single instant transfer scam?");
  await expect(
    page.getByText(
      "Where a customer was deceived into sending an instant transfer to a fraudster, the bank reimburses up to " +
        "$2,500 per incident.",
    ).first(),
  ).toBeVisible();
  await expect(page.getByText("Sources: Instant Transfer Scam Reimbursement Policy")).toBeVisible();
  await shot(page, "answer");
});

test("case page, and a run waiting for facts and for approval", async ({ page }) => {
  await signIn(page, "Vic Moreau");
  await closeOpenRuns(CASES.jon);
  await openCase(page, CASES.jon);
  await shot(page, "case");
  await page.getByRole("button", { name: "Draft a reply" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for the officer to confirm the facts");
  await shot(page, "run-confirm-facts");
  await page.getByRole("button", { name: "Confirm and draft" }).click();
  await expect(page.getByTestId("run-status")).toHaveText("Waiting for a manager's approval");
  await shot(page, "run-after-confirm");
});
