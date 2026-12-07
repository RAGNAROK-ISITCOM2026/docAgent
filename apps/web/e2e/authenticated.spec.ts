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
  // Enter the way a visitor does: ask for a protected route and let the edge's 302 supply
  // `redirect_uri`. Going straight to `${EDGE}/login` reaches Tinyauth with no redirect_uri at
  // all, so it lands on `/continue?redirect_uri=` and falls through to its own `/logout` page --
  // the helper was manufacturing the exact failure the test below exists to catch.
  await page.goto(`${EDGE}/workspace`);
  await page.waitForURL((u) => u.pathname.startsWith("/login"), { timeout: 15_000 });
  await page.getByLabel(/username/i).fill(USER);
  await page.getByLabel(/password/i).fill(PASS);
  await page.getByRole("button", { name: /login|sign in/i }).click();
  // Tinyauth hops through its own /continue route before honouring redirect_uri, so "left
  // /login" is not yet "arrived". Waiting only for that caught the browser mid-flight and
  // reported /continue as the landing page.
  await page.waitForURL(
    (u) => !u.pathname.startsWith("/login") && u.pathname !== "/continue",
    { timeout: 15_000 },
  );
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

  test("the login redirect carries a fixed redirect_uri, not the requested path", async ({
    request,
  }) => {
    // Asked for from a path that is NOT the landing route, because requesting /workspace
    // cannot tell a fixed value apart from a reflected one. A reflected redirect_uri is an
    // open redirect and copies a document-identifying path into Tinyauth's logs; an absent
    // one strands the user on Tinyauth's own /logout page after signing in.
    const res = await request.get(`${EDGE}/runs/00000000-0000-0000-0000-000000000000`, {
      maxRedirects: 0,
    });
    expect(res.status()).toBe(302);
    const location = res.headers()["location"] ?? "";
    const target = new URL(location, EDGE).searchParams.get("redirect_uri") ?? "";
    // Resolved against EDGE so the assertion holds whether the edge writes an absolute
    // redirect_uri (what both edges do today) or a relative one.
    expect(new URL(target, EDGE).pathname).toBe("/workspace");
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
  test("login itself lands on the workspace shell", async ({ page }) => {
    await login(page);
    // Deliberately no page.goto: the landing must come from the edge's fixed redirect_uri.
    // Navigating here would let this test pass even when sign-in strands the user on
    // Tinyauth's own /logout page, which is exactly what happens with no redirect_uri.
    expect(new URL(page.url()).pathname).toBe("/workspace");
    await expect(page.locator("#main")).toBeVisible();
    await expect(page.getByText(/introuvable/i)).toHaveCount(0);
  });

  test("the authenticated shell shows the AI disclosure", async ({ page }) => {
    await login(page);
    await page.goto(`${EDGE}/workspace`);
    // Default locale is "en" (see apps/web/lib/i18n/config.ts)
    await expect(page.getByText(/Produced by an AI/i).first()).toBeVisible();
  });

  test("the privacy surface renders for a signed-in user", async ({ page }) => {
    await login(page);
    await page.goto(`${EDGE}/privacy`);
    await expect(page.locator("#main")).toBeVisible();
    await expect(page.getByText(/introuvable/i)).toHaveCount(0);
  });
});
