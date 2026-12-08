import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { POST as postExport } from "../app/api/exports/route.ts";
import { ExportForm, exportRequestBody } from "../components/review/ExportForm.tsx";
import { ExportThemePicker } from "../components/review/ExportThemePicker.tsx";
import { DEFAULT_EXPORT_THEME, EXPORT_FORMAT_VALUES, EXPORT_THEME_VALUES } from "../lib/contracts.ts";
import { translator } from "../lib/i18n/client.ts";

/**
 * The PDF theme picker (api-v1.yaml `ExportTheme`). The rule under test: a theme travels only
 * with a PDF, it is one of the contract's four values, and the BFF refuses anything else rather
 * than silently rendering a look the reader did not choose.
 */

const API = "http://api.internal:8000";
const RUN_ID = `run-${"0f1e2d3c".repeat(4)}`;

const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];

function stubUpstream() {
  calls = [];
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Promise.resolve(
      new Response(JSON.stringify({ job_id: `job-${"1".repeat(32)}` }), {
        status: 202,
        headers: { "content-type": "application/json" },
      }),
    );
  }) as typeof fetch;
}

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

const sent = (): Record<string, unknown> => JSON.parse(String(calls[0]?.init?.body));

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
  process.env["TRUSTED_PROXY_CIDRS"] = "10.1.0.0/16";
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("the request body the surfaces build", () => {
  test("a PDF export carries the chosen theme", () => {
    for (const theme of EXPORT_THEME_VALUES) {
      const body = exportRequestBody({ runId: RUN_ID, format: "pdf", theme, locale: "fr", idempotencyKey: "k" });
      expect(body.theme).toBe(theme);
    }
  });

  test("docx, json and csv carry no theme at all", () => {
    for (const format of EXPORT_FORMAT_VALUES.filter((value) => value !== "pdf")) {
      const body = exportRequestBody({
        runId: RUN_ID,
        format,
        theme: "original",
        locale: "fr",
        idempotencyKey: "k",
      });
      expect("theme" in body).toBe(false);
      expect(body).toEqual({
        run_id: RUN_ID,
        format,
        include_citations: true,
        locale: "fr",
        idempotency_key: "k",
      });
    }
  });

  test("the default theme is the contract's default", () => {
    expect(DEFAULT_EXPORT_THEME).toBe("classique");
  });
});

describe("the BFF export route", () => {
  test("forwards a valid theme with a PDF", async () => {
    stubUpstream();
    const response = await postExport(
      post({ run_id: RUN_ID, format: "pdf", theme: "original", idempotency_key: "k-1" }),
    );
    expect(response.status).toBe(202);
    expect(sent()).toEqual({ run_id: RUN_ID, format: "pdf", include_citations: true, theme: "original" });
  });

  test("drops a theme sent with any other format", async () => {
    stubUpstream();
    await postExport(post({ run_id: RUN_ID, format: "docx", theme: "moderne", idempotency_key: "k-2" }));
    expect("theme" in sent()).toBe(false);
  });

  test("refuses a theme outside the contract enum before any upstream call", async () => {
    for (const theme of ["fancy", "", "CLASSIQUE", 3, null, ["rapport"]]) {
      stubUpstream();
      const response = await postExport(
        post({ run_id: RUN_ID, format: "pdf", theme, idempotency_key: "k-3" }),
      );
      expect(response.status).toBe(400);
      expect(calls).toHaveLength(0);
    }
  });

  test("a PDF without a theme is forwarded without one, so the contract default applies", async () => {
    stubUpstream();
    await postExport(post({ run_id: RUN_ID, format: "pdf", idempotency_key: "k-4" }));
    expect("theme" in sent()).toBe(false);
  });
});

describe("the picker on screen", () => {
  test("renders the four themes as one radio group, with the chosen one checked", () => {
    const html = renderToStaticMarkup(
      createElement(ExportThemePicker, { value: "original", onChange: () => {}, t: translator("en") }),
    );
    expect(html.match(/type="radio"/g)).toHaveLength(4);
    expect(html.match(/checked=""/g)).toHaveLength(1);
    expect(html).toMatch(/<input[^>]*checked=""[^>]*value="original"/);
    expect(html).toContain("<fieldset");
    expect(html).toContain("<legend");
    // React escapes the catalogue text; the apostrophe arrives as an entity.
    expect(html).toContain("add a note on each cited page, append the report.");
  });

  test("the export form shows the picker for PDF, the default in every locale (ADR 0022)", () => {
    for (const locale of ["fr", "ar"] as const) {
      const html = renderToStaticMarkup(
        createElement(ExportForm, { runId: RUN_ID, locale, canExport: true }),
      );
      expect(html).toContain("theme-picker");
    }
  });
});
