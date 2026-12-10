import { expect, test } from "@playwright/test";
import { CASES, openCase, signIn } from "./helpers";

test("priority officer: sees Rosa's case, which other officers cannot", async ({ page }) => {
  await signIn(page, "Vic Moreau");
  await openCase(page, CASES.rosa);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Complaint from Rosa Delgado");
  const url = page.url();

  await signIn(page, "Sam Okafor");
  await expect(page.getByRole("link", { name: `Case opened ${CASES.rosa}` })).toHaveCount(0);
  await page.goto(url);
  await expect(page.getByRole("heading", { name: "Not found" })).toBeVisible();
  await expect(page.getByText("Rosa Delgado")).toHaveCount(0);
});
