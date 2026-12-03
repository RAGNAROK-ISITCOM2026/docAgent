import { NextResponse, type NextRequest } from "next/server";
import { allowDevCspRelaxation } from "./lib/env";
import { LOCALE_COOKIE, LOCALE_HEADER, isLocale, negotiate } from "./lib/i18n/config";

// Identity headers are asserted by edge-auth only. A request that reached Next carrying its
// own must not have one survive into a route handler, even though lib/session.ts re-checks the
// peer as well: two independent refusals, because an ignored header still gets served.
const CLIENT_FORGEABLE = [
  "remote-name",
  "remote-email",
  "x-forwarded-user",
  "x-forwarded-groups",
  "x-real-ip",
  "x-correlation-id",
  LOCALE_HEADER,
];

function cspFor(nonce: string): string {
  // Next's dev server evaluates the React Fast Refresh runtime as a string, which
  // 'strict-dynamic' alone cannot admit, and the dev overlay opens a websocket. Both
  // relaxations are bound to a non-production build: a production bundle has neither, so this
  // branch is unreachable there and the shipped CSP is unchanged. The environment is read
  // through `lib/env.ts` so this module reads none of it directly.
  const dev = allowDevCspRelaxation();

  // No third-party origin anywhere: no CDN, no remote font, no analytics, no frame ancestor.
  // `connect-src 'self'` is what keeps the browser from ever reaching a provider directly.
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${dev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self'",
    dev ? "connect-src 'self' ws: wss:" : "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "frame-src 'none'",
    "worker-src 'self'",
    "manifest-src 'self'",
    "upgrade-insecure-requests",
  ].join("; ");
}

export function middleware(request: NextRequest): NextResponse {
  const requestHeaders = new Headers(request.headers);
  for (const name of CLIENT_FORGEABLE) requestHeaders.delete(name);

  // Cookie first (an explicit choice), then Accept-Language. Never a path prefix: the locale is
  // not part of a document's identity and must not fork its URL.
  const fromCookie = request.cookies.get(LOCALE_COOKIE)?.value;
  const locale = isLocale(fromCookie)
    ? fromCookie
    : negotiate(request.headers.get("accept-language"));
  requestHeaders.set(LOCALE_HEADER, locale);

  const nonce = crypto.randomUUID().replaceAll("-", "");
  const csp = cspFor(nonce);
  // Next reads the CSP off the request headers to nonce its own bootstrap scripts.
  requestHeaders.set("content-security-policy", csp);

  const response = NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", csp);
  response.headers.set("Content-Language", locale);
  response.headers.append("Vary", "Accept-Language");

  if (fromCookie !== locale) {
    // Strictly necessary, host-scoped, no tracker. Direction is derived, never stored.
    response.cookies.set(LOCALE_COOKIE, locale, {
      httpOnly: false,
      sameSite: "lax",
      secure: request.nextUrl.protocol === "https:",
      path: "/",
      maxAge: 60 * 60 * 24 * 365,
    });
  }

  if (request.nextUrl.pathname.startsWith("/api/")) {
    response.headers.set("Cache-Control", "no-store, private");
  }

  return response;
}

export const config = {
  // /healthz is excluded: the container healthcheck must not depend on locale negotiation, a
  // cookie, or a CSP nonce.
  matcher: ["/((?!healthz|_next/static|_next/image|favicon.ico).*)"],
};
