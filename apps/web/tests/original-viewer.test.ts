import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { GET as getOriginal } from "../app/api/documents/[documentId]/versions/[versionId]/original/route.ts";
import { BlockTooltip } from "../components/reader/OriginalPage.tsx";
import { TextPages } from "../components/reader/ExtractedDocument.tsx";
import { loadOriginal, readCapped, type PdfDocLike, type PdfTaskLike } from "../components/reader/originalLoader.ts";
import {
  LEGEND_KINDS,
  MAX_CANVAS_PIXELS,
  PDF_LOAD_OPTIONS,
  PDF_SCRIPTING_ENABLED,
  canvasScale,
  clampZoom,
  confidencePercent,
  fitWidthZoom,
  legendKindOf,
  overlayRect,
  positionedBlocks,
  unavailableReason,
} from "../components/reader/originalOverlay.ts";
import { translator } from "../lib/i18n/client.ts";
import type { DocumentTextPage } from "../lib/contracts.ts";

/**
 * The original-PDF viewer (api-v1.yaml 1.8.0). pdf.js itself is not run here: the rules that
 * decide what a PDF may do, where a box lands and when the text view takes over are pure, and
 * the BFF route is exercised against a stubbed upstream.
 */

const read = (file: string): string => readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
const code = (file: string): string =>
  read(file)
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");

const VIEWER_FILES = [
  "components/reader/originalLoader.ts",
  "components/reader/OriginalViewer.tsx",
  "components/reader/OriginalPage.tsx",
  "components/reader/ExtractedDocument.tsx",
  "components/reader/originalOverlay.ts",
  "components/reader/pdfDocument.ts",
];

const t = translator("en");

// ------------------------------------------------------------------ the BFF route

const API = "http://api.internal:8000";
const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];
let cancelled = false;

function stubUpstream(
  status: number,
  contentType: string,
  body = "%PDF-1.7 bytes",
  details: Record<string, string> | null = null,
) {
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
      new Response(
        status === 200
          ? stream
          : JSON.stringify({
              code: "conflict",
              correlation_id: "req-0001-abcd",
              message: "original_not_pdf: secret upstream prose",
              retryable: false,
              ...(details === null ? {} : { details }),
            }),
        { status, headers: { "content-type": contentType } },
      ),
    );
  }) as typeof fetch;
}

const IDENTITY = {
  "x-forwarded-for": "203.0.113.7, 10.1.0.9",
  "remote-user": "u-0ab12cd3",
  "remote-groups": "reader",
  "x-request-id": "req-0001-abcd",
};

function get(documentId: string, versionId: string, extra: Record<string, string> = {}) {
  return getOriginal(new Request("http://web.local/api/documents/x/versions/y/original", { headers: { ...IDENTITY, ...extra } }), {
    params: Promise.resolve({ documentId, versionId }),
  });
}

describe("GET /api/documents/{id}/versions/{version}/original", () => {
  beforeEach(() => {
    process.env["API_INTERNAL_URL"] = API;
    process.env["TRUSTED_PROXY_CIDRS"] = "10.1.0.0/16";
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  test("streams a PDF as a sandboxed attachment with no filename, no-store, nosniff", async () => {
    stubUpstream(200, "application/pdf");
    const response = await get("doc-1", "ver-1", { "sec-fetch-dest": "empty" });
    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/documents/doc-1/versions/ver-1/original`);
    expect(response.headers.get("content-type")).toBe("application/pdf");
    expect(response.headers.get("content-disposition")).toBe("attachment");
    expect(response.headers.get("content-security-policy")).toBe("sandbox; default-src 'none'");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("cache-control")).toBe("no-store, private");
    expect(await response.text()).toBe("%PDF-1.7 bytes");
  });

  test("only a fetch is served: navigations, frames and plugins are refused before upstream", async () => {
    for (const destination of ["document", "iframe", "embed", "object", "frame", "image"]) {
      stubUpstream(200, "application/pdf");
      const response = await get("doc-1", "ver-1", { "sec-fetch-dest": destination });
      expect(response.status).toBe(403);
      expect(calls).toHaveLength(0);
    }
  });

  test("an allowlisted reason_code is passed through; any other reason is not", async () => {
    stubUpstream(409, "application/json", "", { reason_code: "document_restricted" });
    const known = (await (await get("doc-1", "ver-1")).json()) as Record<string, unknown>;
    expect(known["reason_code"]).toBe("document_restricted");
    expect(known["message_key"]).toBe("error.conflict");

    stubUpstream(409, "application/json", "", { reason_code: "some_internal_reason" });
    const other = (await (await get("doc-1", "ver-1")).json()) as Record<string, unknown>;
    expect("reason_code" in other).toBe(false);

    stubUpstream(409, "application/json", "", { reason_code: "Not A Code <b>" });
    const bad = (await (await get("doc-1", "ver-1")).json()) as Record<string, unknown>;
    expect("reason_code" in bad).toBe(false);
  });

  test("refuses a malformed id before any upstream call", async () => {
    for (const [documentId, versionId] of [
      ["doc 1", "ver-1"],
      ["doc-1", "ver/../x"],
      ["", "ver-1"],
      ["doc-1", "x".repeat(65)],
    ] as const) {
      stubUpstream(200, "application/pdf");
      const response = await get(documentId, versionId);
      expect(response.status).toBe(400);
      expect(calls).toHaveLength(0);
    }
  });

  test("an upstream media type other than PDF is refused and its body cancelled", async () => {
    stubUpstream(200, "text/html");
    const response = await get("doc-1", "ver-1");
    expect(response.status).toBe(415);
    expect(cancelled).toBe(true);
  });

  test("an upstream 409 passes through as a mapped error, never upstream prose", async () => {
    stubUpstream(409, "application/json");
    const response = await get("doc-1", "ver-1");
    expect(response.status).toBe(409);
    const body = await response.text();
    expect(body).toContain("message_key");
    expect(body).not.toContain("secret upstream prose");
  });
});

// ------------------------------------------------------------------ overlay geometry

describe("bbox to pixels", () => {
  test("fractions map onto the drawn page size", () => {
    expect(overlayRect({ x0: 0.1, y0: 0.2, x1: 0.6, y1: 0.5 }, 600, 800)).toEqual({
      left: 60,
      top: 160,
      width: 300,
      height: 240,
    });
  });

  test("a null, absent or malformed box is ignored", () => {
    for (const bbox of [null, undefined, "0,0,1,1", { x0: 0, y0: 0, x1: 1 }, { x0: "0", y0: 0, x1: 1, y1: 1 }, { x0: Number.NaN, y0: 0, x1: 1, y1: 1 }]) {
      expect(overlayRect(bbox, 600, 800)).toBeNull();
    }
    expect(overlayRect({ x0: 0, y0: 0, x1: 1, y1: 1 }, 0, 800)).toBeNull();
  });

  test("slightly past an edge is clamped; far outside or inverted is dropped", () => {
    expect(overlayRect({ x0: -0.01, y0: 0.5, x1: 1.01, y1: 1.005 }, 100, 100)).toEqual({
      left: 0,
      top: 50,
      width: 100,
      height: 50,
    });
    expect(overlayRect({ x0: 0, y0: 0, x1: 1.5, y1: 1 }, 100, 100)).toBeNull();
    expect(overlayRect({ x0: -0.3, y0: 0, x1: 0.5, y1: 1 }, 100, 100)).toBeNull();
    expect(overlayRect({ x0: 0.6, y0: 0, x1: 0.4, y1: 1 }, 100, 100)).toBeNull();
    expect(overlayRect({ x0: 0.2, y0: 0.3, x1: 0.4, y1: 0.3 }, 100, 100)).toBeNull();
  });

  test("blocks are drawn in reading order, and only the ones with a position", () => {
    const page: DocumentTextPage = {
      page_number: 1,
      needs_review: false,
      blocks: [
        { block_id: "b-3", text: "third", reading_index: 2, bbox: { x0: 0, y0: 0.6, x1: 1, y1: 0.7 } },
        { block_id: "b-x", text: "no position", reading_index: 0, bbox: null },
        { block_id: "b-1", text: "first", reading_index: 0, bbox: { x0: 0, y0: 0, x1: 1, y1: 0.1 } },
        { block_id: "b-2", text: "second", reading_index: 1, kind: "table", bbox: { x0: 0, y0: 0.3, x1: 1, y1: 0.5 } },
      ],
    };
    const drawn = positionedBlocks(page);
    expect(drawn.map((entry) => entry.block.block_id)).toEqual(["b-1", "b-2", "b-3"]);
    expect(drawn[1]?.kind).toBe("table");
    expect(positionedBlocks(undefined)).toEqual([]);
  });

  test("confidence is a whole percentage, or unknown", () => {
    expect(confidencePercent(0.934)).toBe(93);
    expect(confidencePercent(null)).toBeNull();
    expect(confidencePercent(1.2)).toBeNull();
  });

  test("canvases stay under the pixel cap; zoom stays in range", () => {
    expect(canvasScale(600, 800, 2)).toBe(2);
    const big = canvasScale(4000, 5000, 3);
    expect(4000 * big * 5000 * big <= MAX_CANVAS_PIXELS + 1).toBe(true);
    expect(canvasScale(600, 800, Number.NaN)).toBe(1);
    expect(fitWidthZoom(918, 612)).toBe(1.5);
    expect(clampZoom(10)).toBe(3);
    expect(clampZoom(0.1)).toBe(0.5);
  });
});

// ------------------------------------------------------------------ colours and legend

describe("legend", () => {
  test("every block kind folds onto one legend entry, unknown onto other", () => {
    expect(legendKindOf("paragraph")).toBe("text");
    expect(legendKindOf("Heading")).toBe("heading");
    expect(legendKindOf("table")).toBe("table");
    expect(legendKindOf("figure")).toBe("figure");
    expect(legendKindOf("signature")).toBe("signature");
    expect(legendKindOf("stamp")).toBe("stamp");
    expect(legendKindOf("handwriting")).toBe("handwriting");
    expect(legendKindOf("barcode")).toBe("other");
    expect(legendKindOf(null)).toBe("other");
    expect(legendKindOf("<script>")).toBe("other");
  });

  test("each legend entry has its own colour token and border pattern, and a label", () => {
    const css = read("app/globals.css");
    const colours = new Set<string>();
    for (const kind of LEGEND_KINDS) {
      const rule = new RegExp(`\\.ov-swatch--${kind} \\{ --ov-kind: (var\\(--dga-[a-z-]+\\)); --ov-style: (solid|double|dashed|dotted); \\}`);
      const match = rule.exec(css);
      expect(match !== null).toBe(true);
      colours.add(match![1]!);
    }
    expect(colours.size).toBe(LEGEND_KINDS.length);
  });
});

// ------------------------------------------------------------------ fallback and text

describe("fallback to the text view", () => {
  test("each 409 reason has its own note; a 409 without a known reason is not called 'not a PDF'", () => {
    expect(unavailableReason(409, "original_not_pdf")).toBe("reader.original.notPdf");
    expect(unavailableReason(409, "document_restricted")).toBe("reader.original.restricted");
    expect(unavailableReason(409, "original_too_large")).toBe("reader.original.tooLarge");
    expect(unavailableReason(409, "original_not_available")).toBe("reader.original.notYet");
    expect(unavailableReason(409)).toBe("reader.original.unavailable");
    expect(unavailableReason(409, "anything_else")).toBe("reader.original.unavailable");
    expect(unavailableReason(403)).toBe("reader.original.forbidden");
    expect(unavailableReason(404)).toBe("reader.original.notFound");
    expect(unavailableReason(503)).toBe("reader.original.unavailable");
  });

  test("a refused original hands its reason to the parent, which switches to text", () => {
    const viewer = code("components/reader/OriginalViewer.tsx");
    expect(viewer).toContain('if (outcome.kind === "unavailable") unavailable.current(outcome.messageKey);');
    const parent = code("components/reader/ExtractedDocument.tsx");
    expect(parent).toContain('setView("text");');
    expect(parent).toContain("setUnavailableKey(key);");
  });

  test("the text view still renders every block as selectable, escaped text", () => {
    const html = renderToStaticMarkup(
      createElement(TextPages, {
        documentId: "doc-1",
        locale: "en",
        pages: [{ page_number: 1, needs_review: false, blocks: [{ block_id: "b-1", text: "<b>bold?</b>" }] }],
      }),
    );
    expect(html).not.toContain("<b>");
    expect(html).toContain("&lt;b&gt;bold?&lt;/b&gt;");
    expect(html).toContain('role="button"');
  });
});

describe("tooltips", () => {
  test("extracted text is escaped, bidi-isolated and stripped of overrides", () => {
    const html = renderToStaticMarkup(
      createElement(BlockTooltip, {
        id: "tip-1",
        positioned: {
          block: { block_id: "b-1", text: "<img src=x onerror=alert(1)>‮gnp.exe", confidence: 0.81, language: "fr" },
          kind: "text",
          unit: { left: 0, top: 0, width: 1, height: 0.1 },
        },
        rect: { left: 10, top: 300, width: 200, height: 40 },
        pageWidth: 600,
        label: t("reader.original.kind.text"),
        t,
        locale: "en",
        onEnter: () => {},
        onLeave: () => {},
      }),
    );
    expect(html).not.toContain("<img");
    expect(html).toContain("&lt;img src=x onerror=alert(1)&gt;");
    expect(html).not.toContain("‮");
    expect(html).toContain('class="dga-untrusted-text ov-tip__text"');
    expect(html).toContain(t("reader.original.confidence", { percent: 81 }));
    expect(html).toContain('role="tooltip"');
  });
});

// ------------------------------------------------------------------ pdf.js locked down

describe("pdf.js", () => {
  test("no option that executes document content is enabled", () => {
    expect(PDF_LOAD_OPTIONS.isEvalSupported).toBe(false);
    expect(PDF_LOAD_OPTIONS.enableXfa).toBe(false);
    expect(PDF_LOAD_OPTIONS.useWasm).toBe(false);
    expect(PDF_SCRIPTING_ENABLED).toBe(false);
    for (const file of VIEWER_FILES) {
      const source = code(file);
      expect(source).not.toMatch(/enableScripting:\s*true|isEvalSupported:\s*true|enableXfa:\s*true/);
      expect(source).not.toMatch(/pdf\.sandbox|pdf_viewer|AnnotationLayer|TextLayer/);
      // Nothing fetched on the PDF's behalf, and no third-party origin.
      expect(source).not.toMatch(/cMapUrl|standardFontDataUrl|wasmUrl|iccUrl|https?:\/\//);
    }
  });

  test("the worker is a bundled asset of this app, and getDocument gets bytes plus the locked options only", () => {
    const loader = code("components/reader/pdfDocument.ts");
    expect(loader).toContain('new URL(\n      "pdfjs-dist/legacy/build/pdf.worker.min.mjs",\n      import.meta.url,\n    )');
    expect(loader).toContain("getDocument({ data: bytes, ...PDF_LOAD_OPTIONS })");
  });

  test("the dependency is pinned to an exact version", () => {
    const manifest = JSON.parse(read("package.json")) as { dependencies: Record<string, string> };
    expect(manifest.dependencies["pdfjs-dist"]).toBe("5.4.624");
  });

  test("the CSP already serves workers from our own origin only", () => {
    const middleware = read("middleware.ts");
    expect(middleware).toContain(`"worker-src 'self'"`);
    expect(middleware).not.toContain("wasm-unsafe-eval");
  });
});

// ------------------------------------------------------------------ catalogues

test("every key the viewer uses exists in fr, ar and en", () => {
  const used = new Set<string>();
  for (const file of VIEWER_FILES) {
    for (const match of read(file).matchAll(/"((?:reader\.(?:original|view))\.[A-Za-z.]+)"/g)) {
      if (!match[1]!.endsWith(".")) used.add(match[1]!);
    }
  }
  for (const kind of LEGEND_KINDS) used.add(`reader.original.kind.${kind}`);
  for (const view of ["original", "text"]) used.add(`reader.view.${view}`);
  for (const status of [409, 403, 404, 503]) used.add(unavailableReason(status));
  for (const reason of ["original_not_pdf", "original_too_large", "original_not_available", "document_restricted"]) {
    used.add(unavailableReason(409, reason));
  }
  expect(used.size).toBeGreaterThan(30);
  for (const locale of ["fr", "ar", "en"]) {
    const catalog = JSON.parse(read(`messages/${locale}.json`)) as Record<string, string>;
    for (const key of used) {
      expect(`${locale}:${key}:${(catalog[key] ?? "").trim().length > 0}`).toBe(`${locale}:${key}:true`);
    }
  }
});

// ------------------------------------------------------------------ the loader

function streamOf(...chunks: number[]): { stream: ReadableStream<Uint8Array>; state: { cancelled: boolean; pulled: number } } {
  const state = { cancelled: false, pulled: 0 };
  let index = 0;
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (index >= chunks.length) {
        controller.close();
        return;
      }
      state.pulled += 1;
      controller.enqueue(new Uint8Array(chunks[index++]!));
    },
    cancel() {
      state.cancelled = true;
    },
  });
  return { stream, state };
}

const fakeDoc: PdfDocLike = {
  numPages: 2,
  getPage: async () => ({ getViewport: () => ({ width: 612, height: 792 }) }),
};

function fakeTask(): PdfTaskLike<PdfDocLike> & { destroyed: number } {
  const task = {
    destroyed: 0,
    promise: Promise.resolve(fakeDoc),
    destroy: async () => {
      task.destroyed += 1;
    },
  };
  return task;
}

const pdfResponse = (stream: ReadableStream<Uint8Array>) =>
  new Response(stream, { status: 200, headers: { "content-type": "application/pdf" } });

describe("loading the original", () => {
  test("the download is aborted as soon as it passes the cap, without reading the rest", async () => {
    const { stream, state } = streamOf(400, 400, 400, 400, 400);
    expect(await readCapped(stream, 1000, () => false)).toBe("too_large");
    expect(state.cancelled).toBe(true);
    expect(state.pulled < 5).toBe(true);
  });

  test("a body under the cap is returned whole", async () => {
    const { stream } = streamOf(3, 4);
    const bytes = await readCapped(stream, 1000, () => false);
    expect(bytes instanceof Uint8Array ? bytes.byteLength : -1).toBe(7);
  });

  test("a loading task that appears after unmount is destroyed, and nothing is reported", async () => {
    let cancelled = false;
    const task = fakeTask();
    const told: unknown[] = [];
    const outcome = await loadOriginal({
      url: "/api/x",
      fetchImpl: async () => pdfResponse(streamOf(10).stream),
      open: async () => {
        cancelled = true; // the viewer unmounts while pdf.js is opening the document
        return task;
      },
      isCancelled: () => cancelled,
      onTask: (created) => told.push(created),
    });
    expect(outcome).toEqual({ kind: "cancelled" });
    expect(task.destroyed).toBe(1);
    expect(told).toHaveLength(0);
  });

  test("cancelling during the download stops reading and opens nothing", async () => {
    let cancelled = false;
    let opened = 0;
    const outcome = await loadOriginal({
      url: "/api/x",
      fetchImpl: async () => {
        cancelled = true;
        return pdfResponse(streamOf(10).stream);
      },
      open: async () => {
        opened += 1;
        return fakeTask();
      },
      isCancelled: () => cancelled,
      onTask: () => {},
    });
    expect(outcome).toEqual({ kind: "cancelled" });
    expect(opened).toBe(0);
  });

  test("a 409 with a reason becomes that reason's note; a big stream becomes too-large", async () => {
    const restricted = await loadOriginal({
      url: "/api/x",
      fetchImpl: async () =>
        new Response(JSON.stringify({ code: "conflict", reason_code: "document_restricted" }), {
          status: 409,
          headers: { "content-type": "application/json" },
        }),
      open: async () => fakeTask(),
      isCancelled: () => false,
      onTask: () => {},
    });
    expect(restricted).toEqual({ kind: "unavailable", messageKey: "reader.original.restricted" });

    const big = await loadOriginal({
      url: "/api/x",
      fetchImpl: async () => pdfResponse(streamOf(600, 600).stream),
      open: async () => fakeTask(),
      isCancelled: () => false,
      onTask: () => {},
      maxBytes: 1000,
    });
    expect(big).toEqual({ kind: "unavailable", messageKey: "reader.original.tooLarge" });
  });

  test("a readable PDF loads with its page sizes", async () => {
    const task = fakeTask();
    const outcome = await loadOriginal({
      url: "/api/x",
      fetchImpl: async () => pdfResponse(streamOf(10).stream),
      open: async () => task,
      isCancelled: () => false,
      onTask: () => {},
    });
    expect(outcome.kind).toBe("loaded");
    expect(outcome.kind === "loaded" ? outcome.sizes : []).toEqual([
      { width: 612, height: 792 },
      { width: 612, height: 792 },
    ]);
    expect(task.destroyed).toBe(0);
  });
});
