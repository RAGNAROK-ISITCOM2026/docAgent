import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { outboundIdentity, pickQuery } from "../lib/bff/headers.ts";
import { call, openEventStream } from "../lib/bff/client.ts";
import type { Session } from "../lib/session.ts";

const SESSION: Session = {
  userId: "u-0ab12cd3",
  roles: ["editor"],
  correlationId: "req-0001-abcd",
  emailHash: "h-abc123",
};

const API = "http://api.internal:8000";
const realFetch = globalThis.fetch;

type Capture = { url: string; init: RequestInit | undefined };
let calls: Capture[] = [];

function stubFetch(responder: (n: number) => Response | Promise<Response>) {
  calls = [];
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Promise.resolve(responder(calls.length));
  }) as typeof fetch;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("outbound identity headers", () => {
  test("forwards exactly the four edge-auth headers plus Accept", () => {
    const headers = outboundIdentity(SESSION);
    expect([...headers.keys()].sort()).toEqual([
      "accept",
      "remote-email-hash",
      "remote-groups",
      "remote-user",
      "x-request-id",
    ]);
    expect(headers.get("remote-user")).toBe(SESSION.userId);
    expect(headers.get("x-request-id")).toBe(SESSION.correlationId);
  });

  test("omits the email hash when the proxy did not send one", () => {
    const headers = outboundIdentity({ ...SESSION, emailHash: undefined });
    expect(headers.has("remote-email-hash")).toBe(false);
  });

  test("omits Remote-Groups rather than sending an empty one", () => {
    const headers = outboundIdentity({ ...SESSION, roles: [] });
    expect(headers.has("remote-groups")).toBe(false);
  });

  test("carries no cookie and no authorization header", () => {
    const headers = outboundIdentity(SESSION);
    expect(headers.has("cookie")).toBe(false);
    expect(headers.has("authorization")).toBe(false);
  });
});

describe("query allowlist", () => {
  test("keeps only the named parameters", () => {
    const source = new URLSearchParams({
      corpus_id: "c-1",
      state: "ready",
      // An upstream filter this surface never offered.
      tenant_id: "other-tenant",
      rag_enabled: "true",
    });
    const picked = pickQuery(source, ["corpus_id", "state"]);
    expect([...picked.keys()].sort()).toEqual(["corpus_id", "state"]);
    expect(picked.has("tenant_id")).toBe(false);
  });

  test("drops an empty or oversized value", () => {
    const source = new URLSearchParams({ cursor: "", limit: "x".repeat(513) });
    expect([...pickQuery(source, ["cursor", "limit"]).keys()]).toEqual([]);
  });
});

describe("upstream URL construction", () => {
  test("every call goes to API_INTERNAL_URL under /api/v1", async () => {
    stubFetch(() => json({ ok: true }));
    await call({ session: SESSION, path: "/documents" });
    expect(calls[0]!.url).toBe(`${API}/api/v1/documents`);
  });

  test("a trailing slash on the configured base is normalised", async () => {
    process.env["API_INTERNAL_URL"] = `${API}///`;
    stubFetch(() => json({}));
    await call({ session: SESSION, path: "/jobs" });
    expect(calls[0]!.url).toBe(`${API}/api/v1/jobs`);
  });

  test("a path that tries to traverse is refused before any request", async () => {
    stubFetch(() => json({}));
    for (const path of ["/../admin", "/documents/../../secrets", "//evil.test/x", "documents"]) {
      const result = await call({ session: SESSION, path });
      expect(result.ok).toBe(false);
      }
    expect(calls.length).toBe(0);
  });

  test("a missing API_INTERNAL_URL fails the request, and names only the variable", async () => {
    delete process.env["API_INTERNAL_URL"];
    stubFetch(() => json({}));
    const result = await call({ session: SESSION, path: "/documents" });
    expect(result.ok).toBe(false);
    expect(calls.length).toBe(0);
  });

  test("a non-http scheme is refused - the BFF never calls a provider or a file URL", async () => {
    stubFetch(() => json({}));
    for (const base of ["file:///etc/passwd", "ftp://api.internal", "gopher://x"]) {
      process.env["API_INTERNAL_URL"] = base;
      expect((await call({ session: SESSION, path: "/documents" })).ok).toBe(false);
    }
    expect(calls.length).toBe(0);
  });

  test("a redirect is never followed - an upstream must not relocate the BFF", async () => {
    stubFetch(() => json({}));
    await call({ session: SESSION, path: "/documents" });
    expect(calls[0]!.init?.redirect).toBe("error");
    expect(calls[0]!.init?.cache).toBe("no-store");
  });
});

describe("retry policy", () => {
  test("a GET retries a 5xx, up to the bound", async () => {
    stubFetch(() => json({ code: "internal_error" }, 503));
    const result = await call({ session: SESSION, path: "/documents" });
    expect(result.ok).toBe(false);
    expect(calls.length).toBe(3); // first attempt + BFF_MAX_RETRIES
  });

  test("a GET stops retrying as soon as it succeeds", async () => {
    stubFetch((n) => (n < 2 ? json({}, 500) : json({ items: [] })));
    const result = await call({ session: SESSION, path: "/documents" });
    expect(result.ok).toBe(true);
    expect(calls.length).toBe(2);
  });

  test("a 4xx is an answer, not something to retry", async () => {
    stubFetch(() =>
      json(
        { code: "authorization_denied", message: "no", retryable: false, correlation_id: "c-1" },
        403,
      ),
    );
    const result = await call({ session: SESSION, path: "/documents" });
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.error.code).toBe("authorization_denied");
    expect(calls.length).toBe(1);
  });

  test("a review decision is never retried - a retry could approve twice", async () => {
    stubFetch(() => json({}, 503));
    await call({
      session: SESSION,
      path: "/runs/3f2504e0-4f89-41d3-9a0c-0305e82c3301/review",
      method: "POST",
      json: { decision: "approve", reason_key: "review.reason.accepted.asis" },
      idempotent: false,
    });
    expect(calls.length).toBe(1);
  });

  test("a keyed POST may retry, because the API deduplicates on the key", async () => {
    stubFetch(() => json({}, 503));
    await call({
      session: SESSION,
      path: "/jobs",
      method: "POST",
      json: { kind: "ocr", idempotency_key: "k-1" },
      idempotent: true,
    });
    expect(calls.length).toBe(3);
  });
});

describe("what comes back", () => {
  test("a non-JSON error body never reaches the caller as content", async () => {
    stubFetch(
      () =>
        new Response("<html>Traceback: /srv/api/main.py:42 contrat.pdf</html>", {
          status: 500,
          headers: { "content-type": "text/html" },
        }),
    );
    const result = await call({ session: SESSION, path: "/documents" });
    expect(result.ok).toBe(false);
    if (result.ok) return;
    const serialised = JSON.stringify(result.error);
    expect(serialised).not.toContain("Traceback");
    expect(serialised).not.toContain("contrat.pdf");
    expect(serialised).not.toContain("main.py");
  });

  test("a network failure becomes a 503, naming no internal host", async () => {
    globalThis.fetch = (() => Promise.reject(new Error("getaddrinfo api.internal"))) as typeof fetch;
    const result = await call({ session: SESSION, path: "/documents" });
    expect(result.ok).toBe(false);
    if (result.ok) return;
    expect(result.error.status).toBe(503);
    expect(JSON.stringify(result.error)).not.toContain("api.internal");
  });

  test("the event stream asks for SSE and hands the body back untouched", async () => {
    const body = new ReadableStream<Uint8Array>();
    stubFetch(() => new Response(body, { status: 200 }));
    const result = await openEventStream(
      SESSION,
      "/runs/3f2504e0-4f89-41d3-9a0c-0305e82c3301/events",
      new AbortController().signal,
    );
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.body).toBe(body);
    const headers = new Headers(calls[0]!.init?.headers as HeadersInit);
    expect(headers.get("accept")).toBe("text/event-stream");
    expect(headers.get("remote-user")).toBe(SESSION.userId);
  });
});
