import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { POST as patchRoute } from "../app/api/reports/[runId]/patch/route.ts";
import { POST as restoreRoute } from "../app/api/reports/[runId]/restore/route.ts";
import { parsePatchBody, parseRestoreBody } from "../lib/bff/report-patch.ts";

const API = "http://api.internal:8000";
const TRUSTED = "10.1.0.0/16";
const RUN_ID = `run-${"0f1e2d3c".repeat(4)}`;

const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];

function stubUpstream(status = 201) {
  calls = [];
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Promise.resolve(
      new Response(JSON.stringify({ run_id: RUN_ID, version: 2 }), {
        status,
        headers: { "content-type": "application/json" },
      }),
    );
  }) as typeof fetch;
}

function request(url: string, body: unknown, groups = "reviewer"): Request {
  return new Request(url, {
    method: "POST",
    body: JSON.stringify(body),
    headers: {
      "content-type": "application/json",
      "x-forwarded-for": "203.0.113.7, 10.1.0.9",
      "remote-user": "u-0ab12cd3",
      "remote-groups": groups,
      "x-request-id": "req-0001-abcd",
    },
  });
}

function params<T>(value: T): { params: Promise<T> } {
  return { params: Promise.resolve(value) };
}

const PATCH = {
  base_version: 1,
  decisions: [{ section_id: "s1", decision: "rejected", reason_key: "editor.section.rejected" }],
  reason_key: "editor.patch.reason.saved",
  idempotency_key: "k-1",
};

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
  process.env["TRUSTED_PROXY_CIDRS"] = TRUSTED;
  stubUpstream();
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("parsePatchBody", () => {
  test("rebuilds the body from the contract vocabulary and drops anything else", () => {
    const parsed = parsePatchBody({
      ...PATCH,
      body: "injected prose",
      decisions: [{ ...PATCH.decisions[0], citations: [{ page_number: 1 }] }],
    });
    expect(parsed).toEqual({
      base_version: 1,
      decisions: [{ section_id: "s1", decision: "rejected", reason_key: "editor.section.rejected" }],
      reason_key: "editor.patch.reason.saved",
    });
  });

  test("refuses the whole patch on one malformed decision", () => {
    const bad = [
      { ...PATCH, decisions: [] },
      { ...PATCH, decisions: [{ section_id: "s1", decision: "pending", reason_key: "a.b" }] },
      { ...PATCH, decisions: [{ section_id: "s1", decision: "accepted", reason_key: "Free text" }] },
      {
        ...PATCH,
        decisions: [
          { section_id: "s1", decision: "accepted", reason_key: "a.b" },
          { section_id: "s1", decision: "rejected", reason_key: "a.b" },
        ],
      },
      { ...PATCH, base_version: 0 },
      { ...PATCH, reason_key: "has space" },
    ];
    for (const input of bad) expect(parsePatchBody(input as Record<string, unknown>)).toBeNull();
  });

  test("a restore needs a positive version and a catalogue key", () => {
    expect(parseRestoreBody({ target_version: 1, reason_key: "editor.restore.reason.requested" })).toEqual(
      { target_version: 1, reason_key: "editor.restore.reason.requested" },
    );
    expect(parseRestoreBody({ target_version: "1", reason_key: "a.b" })).toBeNull();
  });
});

describe("POST /api/reports/{runId}/patch and /restore", () => {
  test("forwards a valid patch with an Idempotency-Key", async () => {
    const response = await patchRoute(
      request(`http://web.local/api/reports/${RUN_ID}/patch`, PATCH),
      params({ runId: RUN_ID }),
    );
    expect(response.status).toBe(201);
    expect(calls[0]?.url).toBe(`${API}/api/v1/reports/${RUN_ID}/patch`);
    const headers = new Headers(calls[0]?.init?.headers as HeadersInit);
    expect((headers.get("idempotency-key") ?? "").length).toBeGreaterThan(0);
    const sent = JSON.parse(String(calls[0]?.init?.body));
    expect("idempotency_key" in sent).toBe(false);
    expect(sent.decisions).toHaveLength(1);
  });

  test("refuses a role that cannot decide before any upstream call", async () => {
    const response = await patchRoute(
      request(`http://web.local/api/reports/${RUN_ID}/patch`, PATCH, "reader"),
      params({ runId: RUN_ID }),
    );
    expect(response.status).toBe(403);
    expect(calls).toHaveLength(0);
  });

  test("refuses a malformed run id or body before any upstream call", async () => {
    const badId = await patchRoute(
      request("http://web.local/api/reports/x/patch", PATCH),
      params({ runId: "run/../x" }),
    );
    const badBody = await restoreRoute(
      request(`http://web.local/api/reports/${RUN_ID}/restore`, { target_version: 0 }),
      params({ runId: RUN_ID }),
    );
    expect(badId.status).toBe(400);
    expect(badBody.status).toBe(400);
    expect(calls).toHaveLength(0);
  });

  test("forwards a valid restore", async () => {
    const response = await restoreRoute(
      request(`http://web.local/api/reports/${RUN_ID}/restore`, {
        target_version: 1,
        reason_key: "editor.restore.reason.requested",
        idempotency_key: "k-2",
      }),
      params({ runId: RUN_ID }),
    );
    expect(response.status).toBe(201);
    expect(calls[0]?.url).toBe(`${API}/api/v1/reports/${RUN_ID}/restore`);
  });
});
