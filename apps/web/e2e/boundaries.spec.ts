import { expect, test } from "@playwright/test";
import { CASES, CUSTOMERS, openCase, signIn } from "./helpers";

const VISIBLE: Record<string, string[]> = {
  "Sam Okafor": [CASES.maria, CASES.jon, CASES.aisha, CASES.lee],
  "Vic Moreau": [CASES.maria, CASES.jon, CASES.aisha, CASES.lee, CASES.rosa],
  "Priya Natarajan": [CASES.maria, CASES.jon, CASES.aisha, CASES.lee, CASES.rosa],
  "Olu Adeyemi": [],
};

for (const [person, cases] of Object.entries(VISIBLE)) {
  test(`${person} sees exactly their cases`, async ({ page }) => {
    await signIn(page, person);
    const shown = await page.getByRole("link", { name: /Case opened/ }).allTextContents();
    expect(shown.map((t) => t.replace("Case opened ", "")).sort()).toEqual([...cases].sort());
  });
}

test("a case page names only its own customer and lists no document the officer may not read", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await openCase(page, CASES.maria);
  const text = await page.locator("main").innerText();
  for (const other of CUSTOMERS.filter((c) => c !== "Maria Chen")) expect(text).not.toContain(other);
  expect(text).not.toContain("Fraud file");
});

test("a manager sees the fraud file listed, marked as never for customers, without its text", async ({ page }) => {
  await signIn(page, "Priya Natarajan");
  await openCase(page, CASES.maria);
  await expect(page.getByText("Not for customers: never quoted in a letter.")).toBeVisible();
  await expect(page.getByText("Internal risk score")).toHaveCount(0);
});

test("leak-test markers and retrieval prefixes never show on a case page", async ({ page }) => {
  await signIn(page, "Sam Okafor");
  await openCase(page, CASES.maria);
  const text = await page.locator("main").innerText();
  expect(text).not.toMatch(/Record marker/);
  expect(text.match(/Call notes: Maria Chen/g)?.length).toBe(1);
});
