import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { GET as getArtifact } from "../app/api/exports/[exportId]/route.ts";
import { GET as getManifest } from "../app/api/exports/[exportId]/manifest/route.ts";
import { POST as postExport } from "../app/api/exports/route.ts";
import {
  MAX_POLLS,
  classifyManifestAnswer,
  pollDelayMs,
} from "../components/review/ExportArtifact.tsx";
import {
  defaultExportFormat,
  exportFormatsFor,
  withExportParam,
} from "../components/review/ExportForm.tsx";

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

describe("requesting an export", () => {
  const RUN_ID = `run-${"0f1e2d3c".repeat(4)}`;

  function post(body: unknown): Request {
    return new Request("http://web.local/api/exports", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-forwarded-for": "203.0.113.7, 10.1.0.9",
        "remote-user": "u-0ab12cd3",
        "remote-groups": "reviewer",
        "x-request-id": "req-0001-abcd",
      },
      body: JSON.stringify(body),
    });
  }

  test("an export without citations is refused before any upstream call", async () => {
    stubUpstream(202, "application/json");
    const response = await postExport(
      post({ run_id: RUN_ID, format: "pdf", include_citations: false, idempotency_key: "k-1" }),
    );
    expect(response.status).toBe(400);
    expect(calls).toHaveLength(0);
  });

  test("citations are always sent on, whatever else the body carries", async () => {
    stubUpstream(202, "application/json");
    await postExport(post({ run_id: RUN_ID, format: "docx", locale: "ar", idempotency_key: "k-2" }));
    const sent = JSON.parse(String(calls[0]?.init?.body)) as Record<string, unknown>;
    expect(sent).toEqual({ run_id: RUN_ID, format: "docx", include_citations: true, locale: "ar" });
  });
});

describe("the export form's rules", () => {
  test("PDF is offered but disabled in Arabic, and Word is the default there", () => {
    const arabic = exportFormatsFor("ar");
    expect(arabic.find((entry) => entry.value === "pdf")?.disabled).toBe(true);
    expect(arabic.filter((entry) => entry.disabled)).toHaveLength(1);
    expect(defaultExportFormat("ar")).toBe("docx");
    expect(exportFormatsFor("fr").some((entry) => entry.disabled)).toBe(false);
    expect(defaultExportFormat("fr")).toBe("pdf");
  });

  test("the export id goes into the URL and replaces any earlier one", () => {
    expect(withExportParam("http://web.local/review/run-1?baseline=run-0&export=old#top", "job-1")).toBe(
      "/review/run-1?baseline=run-0&export=job-1#top",
    );
  });
});

describe("following a render", () => {
  test("only a retryable 409 means still rendering; the other answers stop the polling", () => {
    expect(classifyManifestAnswer(200, {})).toEqual({ kind: "ready" });
    expect(classifyManifestAnswer(409, { code: "conflict", retryable: true })).toEqual({
      kind: "rendering",
    });
    expect(classifyManifestAnswer(409, { code: "render_failed", retryable: false })).toEqual({
      kind: "failed",
    });
    expect(classifyManifestAnswer(409, { code: "conflict", retryable: false })).toEqual({
      kind: "unavailable",
    });
    expect(classifyManifestAnswer(404, { message_key: "error.not_found" })).toEqual({
      kind: "error",
      messageKey: "error.not_found",
    });
    // Upstream prose is never a message key.
    expect(classifyManifestAnswer(500, { message: "stack trace" })).toEqual({
      kind: "error",
      messageKey: "error.unexpected",
    });
  });

  test("polling backs off to a ceiling and gives up within minutes", () => {
    expect([0, 1, 2, 3, 10].map(pollDelayMs)).toEqual([2000, 4000, 8000, 15000, 15000]);
    let total = 0;
    for (let attempt = 0; attempt < MAX_POLLS - 1; attempt += 1) total += pollDelayMs(attempt);
    expect(total).toBeLessThanOrEqual(10 * 60 * 1000);
  });
});
