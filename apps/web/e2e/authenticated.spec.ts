import { test, expect } from "@playwright/test";

/**
 * The authenticated path, exercised through the real edge: Tinyauth issues the session,
 * Caddy asserts Remote-User from the forward-auth response, and the web unit renders its
 * shell only because that identity arrived from a trusted peer.
 *
 * EDGE_URL is the edge, not the dev server: hitting Next directly bypasses the very
 * boundary these tests exist to prove.
 */
const EDGE = process.env.DOCAGENT_EDGE_URL ?? "http://127.0.0.1:8080";
const USER = process.env.DOCAGENT_DEV_USER ?? "docagent-dev";
const PASS = process.env.DOCAGENT_DEV_PASSWORD ?? "";

test.skip(!PASS, "DOCAGENT_DEV_PASSWORD not supplied");

async function login(page: import("@playwright/test").Page) {
  await page.goto(`${EDGE}/login`);
  await page.getByLabel(/username/i).fill(USER);
  await page.getByLabel(/password/i).fill(PASS);
  await page.getByRole("button", { name: /login|sign in/i }).click();
  await page.waitForURL((u) => !u.pathname.startsWith("/login"), { timeout: 15_000 });
}

test.describe("unauthenticated, through the edge", () => {
  test("the workspace is refused, not rendered", async ({ request }) => {
    const res = await request.get(`${EDGE}/workspace`, { maxRedirects: 0 });
    expect(res.status()).toBe(302);
    // A fixed landing route, never the requested path: the redirect must not reflect
    // /workspace back, or it would be an open redirect.
    const location = res.headers()["location"] ?? "";
    expect(location).toContain("/login");
    expect(location).not.toContain("/workspace?");
  });

  test("the API answers a typed 401, never an HTML login page", async ({ request }) => {
    const res = await request.get(`${EDGE}/api/v1/documents`, { maxRedirects: 0 });
    expect(res.status()).toBe(401);
    expect(res.headers()["content-type"]).toContain("application/problem+json");
  });

  test("a forged Remote-User does not reach the app", async ({ request }) => {
    // The edge strips it on ingress, so the app still sees an unauthenticated request.
    const res = await request.get(`${EDGE}/workspace`, {
      headers: { "Remote-User": "attacker", "Remote-Groups": "platform_admin" },
      maxRedirects: 0,
    });
    expect(res.status()).toBe(302);
  });
});

test.describe("authenticated, through the edge", () => {
  test("login reaches the workspace shell", async ({ page }) => {
    await login(page);
    await page.goto(`${EDGE}/workspace`);
    await expect(page.locator("#main")).toBeVisible();
    await expect(page.getByText(/introuvable/i)).toHaveCount(0);
  });

  test("the authenticated shell shows the AI disclosure", async ({ page }) => {
    await login(page);
    await page.goto(`${EDGE}/workspace`);
    await expect(page.getByText(/produit par une IA/i).first()).toBeVisible();
  });

  test("the privacy surface renders for a signed-in user", async ({ page }) => {
    await login(page);
    await page.goto(`${EDGE}/privacy`);
    await expect(page.locator("#main")).toBeVisible();
    await expect(page.getByText(/introuvable/i)).toHaveCount(0);
  });
});
