import { defineConfig, devices } from "@playwright/test";

// The host has no Google Chrome; Playwright's own Chromium is already in the shared browser
// cache, so point at it directly rather than making a developer install a second browser.
const CHROMIUM =
  process.env.DOCAGENT_E2E_CHROMIUM ??
  `${process.env.HOME}/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome`;

const BASE_URL = process.env.DOCAGENT_E2E_BASE_URL ?? "http://localhost:3200";

export default defineConfig({
  testDir: "./e2e",
  // A flaky-by-retry suite hides the fail-closed behaviour these tests exist to prove.
  retries: 0,
  fullyParallel: true,
  workers: 4,
  timeout: 30_000,
  expect: { timeout: 7_000 },
  reporter: [["list"], ["html", { open: "never", outputFolder: "e2e-report" }]],
  use: {
    baseURL: BASE_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    launchOptions: { executablePath: CHROMIUM },
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
