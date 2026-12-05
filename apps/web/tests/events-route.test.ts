import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { GET as getEvents } from "../app/api/runs/[runId]/events/route.ts";

const API = "http://api.internal:8000";
const TRUSTED = "10.1.0.0/16";
const RUN_ID = `run-${"0f1e2d3c".repeat(4)}`;

const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];
let stream: ReadableStream<Uint8Array>;

function stubUpstream() {
  calls = [];
  stream = new ReadableStream<Uint8Array>();
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Promise.resolve(
      new Response(stream, {
        status: 200,
        headers: { "content-type": "text/event-stream" },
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

function params<T>(value: T): { params: Promise<T> } {
  return { params: Promise.resolve(value) };
}

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
  process.env["TRUSTED_PROXY_CIDRS"] = TRUSTED;
  stubUpstream();
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("the authenticated AG-UI BFF stream", () => {
  test("forwards the resume cursor and no other caller query", async () => {
    const response = await getEvents(
      request(
        `http://web.local/api/runs/${RUN_ID}/events?last_sequence=12&tenant_id=other`,
      ),
      params({ runId: RUN_ID }),
    );

    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(
      `${API}/api/v1/runs/${RUN_ID}/events?last_sequence=12`,
    );
    expect(response.body).toBe(stream);
  });

  test("opens the first subscription without inventing a resume cursor", async () => {
    const response = await getEvents(
      request(`http://web.local/api/runs/${RUN_ID}/events`),
      params({ runId: RUN_ID }),
    );

    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/runs/${RUN_ID}/events`);
  });

  test("refuses malformed or duplicate cursors before making an upstream request", async () => {
    for (const query of [
      "last_sequence=-1",
      "last_sequence=not-a-number",
      "last_sequence=9007199254740992",
      "last_sequence=1&last_sequence=2",
    ]) {
      calls = [];
      const response = await getEvents(
        request(`http://web.local/api/runs/${RUN_ID}/events?${query}`),
        params({ runId: RUN_ID }),
      );
      expect(response.status).toBe(400);
      expect(calls).toHaveLength(0);
    }
  });

  test("refuses an invalid run id before making an upstream request", async () => {
    const response = await getEvents(
      request("http://web.local/api/runs/../events?last_sequence=1"),
      params({ runId: "../events" }),
    );

    expect(response.status).toBe(400);
    expect(calls).toHaveLength(0);
  });
});
