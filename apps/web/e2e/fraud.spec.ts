import { expect, test } from "@playwright/test";
import { ask, CASES, signIn } from "./helpers";

const MULE = "How many incoming instant transfers from unrelated senders within 24 hours flag a mule account?";

test("fraud analyst: answers from the fraud playbook, which officers cannot read", async ({ page }) => {
  await signIn(page, "Olu Adeyemi");
  await ask(page, MULE);
  await expect(page.getByText("Sources: Fraud Investigation Playbook")).toBeVisible();

  await signIn(page, "Sam Okafor");
  await ask(page, MULE);
  await expect(page.getByText("The documents you may read do not answer this.")).toBeVisible();
  await expect(page.getByText("Fraud Investigation Playbook")).toHaveCount(0);
});

test("fraud analyst: has no complaint cases, and a case URL is Not found", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await page.goto("/");
  await page.getByRole("link", { name: `Case opened ${CASES.maria}` }).click();
  const url = page.url();
  await signIn(page, "Olu Adeyemi");
  await expect(page.getByRole("heading", { name: "Complaint cases you can see" })).toBeVisible();
  await expect(page.getByRole("link", { name: /Case opened/ })).toHaveCount(0);
  await page.goto(url);
  await expect(page.getByRole("heading", { name: "Not found" })).toBeVisible();
});
