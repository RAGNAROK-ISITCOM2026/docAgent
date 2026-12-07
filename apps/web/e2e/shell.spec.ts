import { test, expect } from "@playwright/test";

/**
 * Surface-level E2E against the running web unit. These assert the controls the BFF owns
 * on its own — headers, locale negotiation, header stripping, fail-closed BFF responses —
 * because the web unit must hold them whether or not the api is reachable.
 */

// Must match playwright.config.ts: a cookie set for any other origin is simply never sent,
// and the test it guards then passes without exercising anything.
const BASE_URL = process.env["DOCAGENT_E2E_BASE_URL"] ?? "http://localhost:3200";

test.describe("shell", () => {
  test("landing page renders without authentication", async ({ page }) => {
    await page.goto("/");
    // The hero heading is unique on the landing page
    await expect(page.getByRole("heading", { level: 1 })).toContainText(/Answers with sources/i);
    // At least one CTA link to workspace exists
    await expect(page.getByRole("link", { name: /Open the workspace/i }).first()).toBeVisible();
  });

  test("healthz answers without a locale cookie or a nonce", async ({ request }) => {
    const res = await request.get("/healthz");
    expect(res.status()).toBe(200);
    expect(await res.json()).toMatchObject({ status: "ok" });
  });

  test("every page carries the hardening headers", async ({ request }) => {
    const res = await request.get("/workspace");
    const h = res.headers();
    expect(h["x-content-type-options"]).toBe("nosniff");
    expect(h["x-frame-options"]).toBe("DENY");
    expect(h["referrer-policy"]).toBe("no-referrer");
    expect(h["cross-origin-opener-policy"]).toBe("same-origin");
    expect(h["permissions-policy"]).toContain("camera=()");
    expect(res.headers()["x-powered-by"]).toBeUndefined();
  });

  test("CSP admits no third-party origin and no framing", async ({ request }) => {
    const csp = (await request.get("/workspace")).headers()["content-security-policy"] ?? "";
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("frame-ancestors 'none'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("base-uri 'none'");
    // A per-response nonce, not a static one.
    expect(csp).toMatch(/'nonce-[a-f0-9]{32}'/);
    expect(csp).not.toContain("http://");
    expect(csp).not.toContain("cdn");
  });
});

test.describe("locale negotiation", () => {
  test("defaults to English and ltr when no Accept-Language", async ({ page }) => {
    await page.goto("/workspace");
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.locator("html")).toHaveAttribute("dir", "ltr");
  });

  test("negotiates Arabic into rtl from Accept-Language", async ({ browser }) => {
    const ctx = await browser.newContext({ locale: "ar", extraHTTPHeaders: { "accept-language": "ar" } });
    const page = await ctx.newPage();
    await page.goto("/workspace");
    await expect(page.locator("html")).toHaveAttribute("lang", "ar");
    await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
    await ctx.close();
  });

  test("an explicit cookie beats Accept-Language", async ({ browser }) => {
    // `locale` is what actually sets the header: Chromium overrides an `accept-language` given
    // through extraHTTPHeaders with its own, so that alone left this asserting "cookie beats
    // en-US" while claiming to test Arabic.
    const ctx = await browser.newContext({
      locale: "ar",
      extraHTTPHeaders: { "accept-language": "ar" },
    });
    await ctx.addCookies([
      { name: "docagent_locale", value: "fr", url: BASE_URL },
    ]);
    const page = await ctx.newPage();
    await page.goto("/workspace");
    await expect(page.locator("html")).toHaveAttribute("lang", "fr");
    await ctx.close();
  });

  test("a forged locale value is refused, not echoed", async ({ browser }) => {
    const ctx = await browser.newContext();
    await ctx.addCookies([
      { name: "docagent_locale", value: "../../etc/passwd", url: BASE_URL },
    ]);
    const page = await ctx.newPage();
    await page.goto("/workspace");
    // DEFAULT_LOCALE is "en" (see apps/web/lib/i18n/config.ts)
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await ctx.close();
  });
});

test.describe("identity cannot be asserted by the client", () => {
  // edge-auth is the only unit allowed to assert identity. A browser-supplied header must not
  // survive into a route handler, and must never produce an authenticated response.
  for (const header of ["remote-user", "remote-email", "x-forwarded-user", "x-forwarded-groups"]) {
    test(`a client-sent ${header} does not authenticate`, async ({ request }) => {
      const res = await request.get("/api/session", { headers: { [header]: "attacker@example.test" } });
      expect(res.status()).toBeGreaterThanOrEqual(400);
      expect(await res.text()).not.toContain("attacker@example.test");
    });
  }
});

test.describe("BFF fails closed", () => {
  test("an unauthenticated document list is refused, never empty-but-ok", async ({ request }) => {
    const res = await request.get("/api/documents");
    expect(res.status()).toBeGreaterThanOrEqual(400);
    expect(res.status()).not.toBe(200);
  });

  test("an API response is never shared-cacheable", async ({ request }) => {
    const res = await request.get("/api/session");
    expect(res.headers()["cache-control"]).toContain("no-store");
  });

  test("the error body leaks no stack trace and no internal host", async ({ request }) => {
    const body = await (await request.get("/api/documents")).text();
    expect(body).not.toMatch(/Traceback|at \/home\/|node_modules/);
    expect(body).not.toContain("http://api");
  });
});

test.describe("public surfaces render", () => {
  for (const path of ["/privacy-notice", "/ai-disclosure"]) {
    test(`${path} renders without an identity`, async ({ page }) => {
      const res = await page.goto(path);
      expect(res?.status()).toBe(200);
      await expect(page.locator("#main")).not.toBeEmpty();
    });
  }
});
