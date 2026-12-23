import { expect, test, type Browser, type BrowserContext } from "@playwright/test";
import { signIn } from "./helpers";

/** Sessions are kept on the server (docs/adr/0014): ending one ends it in every browser holding its cookie. */

async function sessionCookie(context: BrowserContext) {
  const cookie = (await context.cookies()).find((c) => c.name === "cw_session");
  expect(cookie).toBeDefined();
  return cookie!;
}

/** Another browser holding a copy of `cookie`. */
async function copiedInto(browser: Browser, cookie: Awaited<ReturnType<typeof sessionCookie>>) {
  const context = await browser.newContext();
  await context.addCookies([cookie]);
  const page = await context.newPage();
  return { context, page };
}

test("a copied session cookie stops working the moment its owner signs out", async ({ page, context, browser }) => {
  await signIn(page, "Sam Okafor");
  const copy = await copiedInto(browser, await sessionCookie(context));
  await copy.page.goto("/");
  await expect(copy.page.getByRole("heading", { level: 1 })).toHaveText("Sam Okafor"); // the copy works, until...

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await copy.page.reload();
  await expect(copy.page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await copy.context.close();
});

test("signing out everywhere ends the user's sessions in every browser", async ({ page, browser }) => {
  const other = await browser.newContext();
  const elsewhere = await other.newPage();
  await signIn(elsewhere, "Sam Okafor");
  await signIn(page, "Sam Okafor");

  await page.getByRole("button", { name: "End all my sessions" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await elsewhere.reload();
  await expect(elsewhere.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await other.close();
});

test("signing in issues a new session and ends one planted in the browser before", async ({ page, context, browser }) => {
  // Someone signs in, and plants their session cookie in another browser before its user signs in there.
  await signIn(page, "Sam Okafor");
  const planted = await sessionCookie(context);
  const victim = await copiedInto(browser, planted);
  await signIn(victim.page, "Priya Natarajan");

  const issued = await sessionCookie(victim.context);
  expect(issued.value).not.toBe(planted.value);
  await page.reload(); // the planted session was ended at sign-in, so it gives its owner no way back in
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await victim.context.close();
});
