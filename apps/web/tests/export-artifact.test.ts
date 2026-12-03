import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { GET as getArtifact } from "../app/api/exports/[exportId]/route.ts";
import { GET as getManifest } from "../app/api/exports/[exportId]/manifest/route.ts";

/**
 * The export download path. This is the only route in the app that returns document bytes to a
 * browser, so the response headers *are* the security surface: a `Content-Type` chosen by
 * anything other than this app turns a stored file into stored XSS, and a filename taken from
 * upstream puts a document-derived string into a `Content-Disposition`.
 */

const API = "http://api.internal:8000";
const TRUSTED = "10.1.0.0/16";
const EXPORT_ID = `job-${"0f1e2d3c".repeat(4)}`;

const PDF = "application/pdf";
const DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];
let cancelled = false;

/** Serves a body under a chosen `Content-Type`, and records whether the body was cancelled. */
function stubUpstream(status: number, contentType: string | null, body = "%PDF-1.7 bytes") {
  calls = [];
  cancelled = false;
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(body));
        controller.close();
      },
      cancel() {
        cancelled = true;
      },
    });
    return Promise.resolve(
      new Response(status === 200 ? stream : JSON.stringify({ code: "not_found" }), {
        status,
        headers: contentType === null ? {} : { "content-type": contentType },
      }),
    );
  }) as typeof fetch;
}

function request(url: string): Request {
  return new Request(url, {
    headers: {
      "x-forwarded-for": "203.0.113.7, 10.1.0.9",
      "remote-user": "u-0ab12cd3",
      "remote-groups": "reviewer",
      "x-request-id": "req-0001-abcd",
    },
  });
}

function params<T>(value: T): { params: Promise<T> } {
  return { params: Promise.resolve(value) };
}

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
  process.env["TRUSTED_PROXY_CIDRS"] = TRUSTED;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("the artefact download", () => {
  test("streams the body and sets this app's own headers", async () => {
    stubUpstream(200, PDF);
    const response = await getArtifact(
      request(`http://web.local/api/exports/${EXPORT_ID}`),
      params({ exportId: EXPORT_ID }),
    );

    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/exports/${EXPORT_ID}`);
    expect(response.headers.get("Content-Type")).toBe(PDF);
    // `attachment` plus a CONSTANT filename: never one from upstream, never one from a document.
    expect(response.headers.get("Content-Disposition")).toBe('attachment; filename="export.pdf"');
    expect(response.headers.get("X-Content-Type-Options")).toBe("nosniff");
    expect(response.headers.get("Cache-Control")).toBe("no-store, private");
    expect(await response.text()).toBe("%PDF-1.7 bytes");
  });

  test("each format gets its own media type and its own constant filename", async () => {
    for (const [type, filename] of [
      [PDF, "export.pdf"],
      [DOCX, "export.docx"],
      ["application/json", "export.json"],
      ["text/csv", "export.csv"],
    ] as const) {
      stubUpstream(200, type);
      const response = await getArtifact(
        request(`http://web.local/api/exports/${EXPORT_ID}`),
        params({ exportId: EXPORT_ID }),
      );
      expect(response.headers.get("Content-Type"), type).toBe(type);
      expect(response.headers.get("Content-Disposition"), type).toBe(
        `attachment; filename="${filename}"`,
      );
    }
  });

  test("a charset parameter still matches the allowlist", async () => {
    stubUpstream(200, "application/json; charset=utf-8");
    const response = await getArtifact(
      request(`http://web.local/api/exports/${EXPORT_ID}`),
      params({ exportId: EXPORT_ID }),
    );
    expect(response.status).toBe(200);
    // Normalised to the essence, so the echoed value is the allowlist's and not the upstream's.
    expect(response.headers.get("Content-Type")).toBe("application/json");
  });

  test("an unlisted media type fails closed and is never echoed", async () => {
    // `text/html` is the one that matters: a CSV served as HTML executes in the reader's origin.
    for (const type of ["text/html", "image/svg+xml", "application/xhtml+xml", "text/plain", null]) {
      stubUpstream(200, type);
      const response = await getArtifact(
        request(`http://web.local/api/exports/${EXPORT_ID}`),
        params({ exportId: EXPORT_ID }),
      );
      expect(response.status, String(type)).toBe(415);
      expect(response.headers.get("Content-Type"), String(type)).toContain("application/json");
      const text = await response.text();
      expect(text, String(type)).not.toContain("text/html");
      expect(text).toContain("unsupported_media_type");
      // The refused body is cancelled, not abandoned: an unread body holds the upstream
      // connection open for the lifetime of the request.
      expect(cancelled, String(type)).toBe(true);
    }
  });

  test("a malformed export id produces no upstream call at all", async () => {
    for (const exportId of ["", "a/b", "with space", "a".repeat(65), "x?y"]) {
      stubUpstream(200, PDF);
      const response = await getArtifact(
        request("http://web.local/api/exports/x"),
        params({ exportId }),
      );
      expect(response.status, JSON.stringify(exportId)).toBe(400);
      expect(calls.length, JSON.stringify(exportId)).toBe(0);
    }
  });

  test("an upstream refusal becomes a mapped error with no upstream prose", async () => {
    stubUpstream(404, "application/json");
    const response = await getArtifact(
      request(`http://web.local/api/exports/${EXPORT_ID}`),
      params({ exportId: EXPORT_ID }),
    );
    expect(response.status).toBe(404);
    const text = await response.text();
    expect(text).toContain("message_key");
    expect(text).not.toContain("%PDF");
  });
});

describe("the manifest", () => {
  test("is forwarded from the contract path", async () => {
    stubUpstream(200, "application/json");
    const response = await getManifest(
      request(`http://web.local/api/exports/${EXPORT_ID}/manifest`),
      params({ exportId: EXPORT_ID }),
    );
    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/exports/${EXPORT_ID}/manifest`);
    // A read: no write-deduplication header.
    expect(new Headers(calls[0]?.init?.headers as HeadersInit).get("Idempotency-Key")).toBeNull();
  });

  test("a traversal in the export id never leaves in an upstream path", async () => {
    stubUpstream(200, "application/json");
    const response = await getManifest(
      request("http://web.local/api/exports/x/manifest"),
      params({ exportId: ".." }),
    );
    // `..` passes the opaque-id alphabet and is stopped by `upstreamUrl`, so either refusal is
    // correct. What must never happen is a request leaving with a traversal in its path.
    expect(response.status).toBeGreaterThanOrEqual(400);
    for (const call of calls) {
      expect(call.url).not.toContain("..");
    }
  });
});
