import { defineConfig } from "@playwright/test";

/** The UX regression suite. It runs inside the pinned Playwright image against the compose stack (make e2e), so
 * screenshots render identically locally and in CI. Flaky tests fail the run rather than being retried quietly. */
const ci = Boolean(process.env.CI);

export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  workers: 1,
  fullyParallel: false,
  retries: ci ? 1 : 0,
  failOnFlakyTests: true,
  reporter: ci ? [["list"], ["html", { open: "never" }]] : [["list"]],
  snapshotPathTemplate: "{testDir}/__screenshots__/{testFilePath}/{arg}{ext}",
  // Steps run in the background and the run page polls for the result, so a status can take a few polls to show.
  expect: { timeout: 10_000, toHaveScreenshot: { animations: "disabled", caret: "hide" } },
  use: {
    baseURL: process.env.CW_WEB_URL ?? "http://127.0.0.1:3000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    viewport: { width: 1200, height: 900 },
  },
});
