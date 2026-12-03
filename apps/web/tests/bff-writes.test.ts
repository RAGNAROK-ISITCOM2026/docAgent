import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { outboundIdentity, writeIdempotencyKey } from "../lib/bff/headers.ts";
import { call } from "../lib/bff/client.ts";
import { isId } from "../lib/bff/route.ts";
import { decodeAguiFrame } from "../lib/agui.ts";
import type { Session } from "../lib/session.ts";

const API = "http://api.internal:8000";
const SESSION: Session = {
  userId: "u-0ab12cd3",
  roles: ["reviewer"],
  correlationId: "req-0001-abcd",
  emailHash: "h-abc123",
};
/** The shape the API actually mints — `run-<32hex>`, not a dashed uuid. */
const RUN_ID = `run-${"a1b2c3d4".repeat(4)}`;
const JOB_ID = `job-${"0f1e2d3c".repeat(4)}`;

const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];

function stubFetch(status = 202, body: unknown = { job_id: JOB_ID }) {
  calls = [];
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      }),
    );
  }) as typeof fetch;
}

function sentHeader(name: string, index = 0): string | null {
  return new Headers(calls[index]?.init?.headers as HeadersInit).get(name);
}

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("opaque prefixed resource ids (ADR 0019)", () => {
  test("a run- and a job- prefixed id are accepted", () => {
    expect(isId(RUN_ID)).toBe(true);
    expect(isId(JOB_ID)).toBe(true);
    // The dashed uuid stays valid: the contract widened, it did not swap one shape for another.
    expect(isId("3f1a2b3c-4d5e-6f70-8192-a3b4c5d6e7f8")).toBe(true);
  });

  test("a malformed id is still refused", () => {
    const bad: (string | undefined)[] = [
      "",
      undefined,
      "run id",
      "run/../secrets",
      "run?x=1",
      "run#frag",
      "run&a=b",
      "run=1",
      "a".repeat(65),
      "run-%2e%2e",
      String.fromCharCode(114, 117, 110, 10, 45, 97),
      String.fromCharCode(114, 117, 110, 0),
    ];
    for (const value of bad) {
      expect(isId(value)).toBe(false);
    }
  });

  test("a prefixed run id reaches the upstream call unchanged", async () => {
    stubFetch(200, { run_id: RUN_ID });
    const result = await call({ session: SESSION, path: `/runs/${RUN_ID}` });
    expect(result.ok).toBe(true);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe(`${API}/api/v1/runs/${RUN_ID}`);
  });

  test("a traversal id that slips past the shape check still never leaves", async () => {
    // `isId` admits `.`, so `..` passes it. The upstream path check is the second refusal.
    expect(isId("..")).toBe(true);
    stubFetch();
    const result = await call({ session: SESSION, path: "/runs/../documents" });
    expect(result.ok).toBe(false);
    expect(calls).toHaveLength(0);
  });

  test("an AG-UI frame carrying a prefixed run id is decoded, not discarded", () => {
    const frame = decodeAguiFrame(
      JSON.stringify({
        event: "step_started",
        run_id: RUN_ID,
        correlation_id: SESSION.correlationId,
        sequence: 1,
        step_id: "analyze",
      }),
    );
    expect(frame).not.toBeNull();
    expect(frame?.runId).toBe(RUN_ID);
  });

  test("an AG-UI frame with a malformed run id is still discarded", () => {
    for (const value of ["", "run id", "a".repeat(65)]) {
      const frame = decodeAguiFrame(
        JSON.stringify({
          event: "step_started",
          run_id: value,
          correlation_id: SESSION.correlationId,
          sequence: 1,
        }),
      );
      expect(frame).toBeNull();
    }
  });
});

describe("Idempotency-Key on every write", () => {
  test("a JSON write carries the header the API requires", async () => {
    stubFetch();
    await call({ session: SESSION, path: "/jobs", method: "POST", json: { kind: "agent" } });
    const key = sentHeader("idempotency-key");
    expect(key).not.toBeNull();
    // `require_idempotency_key` refuses an absent key and one over 128 characters.
    expect(key?.length ?? 0).toBeGreaterThan(0);
    expect(key?.length ?? 999).toBeLessThanOrEqual(128);
  });

  test("a read carries no write key, and its header set is unchanged", async () => {
    stubFetch(200, {});
    await call({ session: SESSION, path: "/jobs" });
    expect(sentHeader("idempotency-key")).toBeNull();
    expect([...outboundIdentity(SESSION).keys()].sort()).toEqual([
      "accept",
      "remote-email-hash",
      "remote-groups",
      "remote-user",
      "x-request-id",
    ]);
  });

  test("the key survives the client's own retry of one write", async () => {
    // First attempt 503, second succeeds: the API must see one key, or it records two jobs.
    calls = [];
    globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), init });
      return Promise.resolve(
        new Response(JSON.stringify({}), {
          status: calls.length === 1 ? 503 : 202,
          headers: { "content-type": "application/json" },
        }),
      );
    }) as typeof fetch;

    await call({
      session: SESSION,
      path: "/jobs",
      method: "POST",
      json: { kind: "agent" },
      clientKey: "write-1",
      idempotent: true,
    });
    expect(calls.length).toBeGreaterThan(1);
    expect(sentHeader("idempotency-key", 0)).toBe(sentHeader("idempotency-key", 1));
  });

  test("the same logical write twice produces the same key", () => {
    const once = writeIdempotencyKey({
      session: SESSION,
      route: "POST /exports",
      payload: { run_id: RUN_ID, format: "pdf" },
    });
    const twice = writeIdempotencyKey({
      session: SESSION,
      route: "POST /exports",
      // Key order differs; the write is the same, so the key must be too.
      payload: { format: "pdf", run_id: RUN_ID },
    });
    expect(once).toBe(twice);
  });

  test("a different write produces a different key", () => {
    const base = { session: SESSION, route: "POST /exports" } as const;
    const keys = new Set([
      writeIdempotencyKey({ ...base, payload: { run_id: RUN_ID, format: "pdf" } }),
      writeIdempotencyKey({ ...base, payload: { run_id: RUN_ID, format: "docx" } }),
      writeIdempotencyKey({ ...base, route: "POST /jobs", payload: { kind: "agent" } }),
      writeIdempotencyKey({ ...base, payload: { run_id: JOB_ID, format: "pdf" } }),
    ]);
    expect(keys.size).toBe(4);
  });

  test("the key is not derived from the session alone", () => {
    // If it were, every write in a session would collide and only the first would apply.
    const a = writeIdempotencyKey({
      session: SESSION,
      route: "POST /jobs",
      payload: { kind: "ocr" },
    });
    const b = writeIdempotencyKey({
      session: SESSION,
      route: "POST /jobs",
      payload: { kind: "agent" },
    });
    expect(a).not.toBe(b);
  });

  test("two users cannot collide on one surface-supplied key", () => {
    const mine = writeIdempotencyKey({ session: SESSION, route: "POST /jobs", clientKey: "k-1" });
    const theirs = writeIdempotencyKey({
      session: { ...SESSION, userId: "u-99887766" },
      route: "POST /jobs",
      clientKey: "k-1",
    });
    expect(mine).not.toBe(theirs);
  });

  test("a surface key fixes the identity even when the body differs", () => {
    const base = { session: SESSION, route: "POST /jobs", clientKey: "submission-7" } as const;
    expect(writeIdempotencyKey({ ...base, payload: { kind: "agent" } })).toBe(
      writeIdempotencyKey({ ...base, payload: { kind: "ocr" } }),
    );
  });

  test("a malformed surface key is ignored rather than forwarded", () => {
    // Falls back to the body, so a client cannot push an unbounded value into the header.
    const key = writeIdempotencyKey({
      session: SESSION,
      route: "POST /jobs",
      payload: { kind: "agent" },
      clientKey: "x".repeat(400),
    });
    expect(key).toBe(
      writeIdempotencyKey({ session: SESSION, route: "POST /jobs", payload: { kind: "agent" } }),
    );
    expect(key.length).toBeLessThanOrEqual(128);
  });

  test("the key carries nothing readable from the body", () => {
    // The fallback material can include the user's own question; only a digest may travel.
    const key = writeIdempotencyKey({
      session: SESSION,
      route: "POST /jobs",
      payload: { kind: "agent", subject: "quelle est la clause de resiliation" },
    });
    expect(key).toMatch(/^w-[0-9a-f]{64}$/);
    expect(key).not.toContain("resiliation");
    expect(key).not.toContain(SESSION.userId);
  });

  test("a multipart upload gets no constant key", async () => {
    // There is no canonical form to hash without buffering the file, and a route-derived key
    // would be identical for every upload by one user — the second would replay the first.
    stubFetch();
    const form = new FormData();
    form.set("file", new Blob(["x"]), "upload.bin");
    await call({ session: SESSION, path: "/documents", method: "POST", body: form });
    expect(sentHeader("idempotency-key")).toBeNull();
  });
});
