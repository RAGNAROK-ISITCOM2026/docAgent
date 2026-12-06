import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { GET as listJobs } from "../app/api/jobs/route.ts";

const API = "http://api.internal:8000";
const TRUSTED = "10.1.0.0/16";
const DOCUMENT_ID = `doc-${"0f1e2d3c".repeat(4)}`;

const realFetch = globalThis.fetch;
let calls: string[] = [];

function stubUpstream() {
  calls = [];
  globalThis.fetch = ((input: RequestInfo | URL) => {
    calls.push(String(input));
    return Promise.resolve(
      new Response(JSON.stringify({ items: [], next_cursor: null }), {
        status: 200,
        headers: { "content-type": "application/json" },
      }),
    );
  }) as typeof fetch;
}

function request(url: string): Request {
  return new Request(url, {
    headers: {
      "x-forwarded-for": "203.0.113.7, 10.1.0.9",
      "remote-user": "u-0ab12cd3",
      "remote-groups": "reader",
      "x-request-id": "req-0001-abcd",
    },
  });
}

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
  process.env["TRUSTED_PROXY_CIDRS"] = TRUSTED;
  stubUpstream();
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("GET /api/jobs", () => {
  test("forwards a well-formed document_id so a document can reach its runs", async () => {
    const response = await listJobs(
      request(`http://web.local/api/jobs?document_id=${DOCUMENT_ID}&limit=10`),
    );
    expect(response.status).toBe(200);
    const sent = new URL(calls[0] ?? "");
    expect(sent.pathname).toBe("/api/v1/jobs");
    expect(sent.searchParams.get("document_id")).toBe(DOCUMENT_ID);
    expect(sent.searchParams.get("limit")).toBe("10");
  });

  test("drops a malformed document_id and any query it was not given", async () => {
    await listJobs(
      request("http://web.local/api/jobs?document_id=..%2Fsecrets&tenant_id=other"),
    );
    const sent = new URL(calls[0] ?? "");
    expect(sent.searchParams.has("document_id")).toBe(false);
    expect(sent.searchParams.has("tenant_id")).toBe(false);
  });
});
