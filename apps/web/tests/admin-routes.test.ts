import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { GET as getModels } from "../app/api/admin/models/route.ts";
import { GET as getCorpora } from "../app/api/admin/corpora/route.ts";
import {
  DELETE as deleteCorpus,
  PUT as putCorpus,
} from "../app/api/admin/corpora/[corpusId]/route.ts";
import {
  DELETE as deleteProvider,
  PUT as putProvider,
} from "../app/api/admin/providers/[providerId]/route.ts";

/**
 * The Admin & Integrations handlers.
 *
 * These are the only write paths in the app that configure *policy* rather than queue work: one
 * decides which legal basis governs a corpus, the other decides whether document text leaves for
 * an external provider. So they are tested for what they refuse and for what they decline to
 * forward, not only for the happy path.
 */

const API = "http://api.internal:8000";
const TRUSTED = "10.1.0.0/16";
const CORPUS = "contracts-2026";

const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];

function stubUpstream(status = 200, body: unknown = {}) {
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

/** A request as edge-auth would present it: identity asserted, proxy as the last XFF hop. */
function request(method: string, url: string, body?: unknown, roles = "tenant_admin"): Request {
  return new Request(url, {
    method,
    headers: {
      "x-forwarded-for": "203.0.113.7, 10.1.0.9",
      "remote-user": "u-0ab12cd3",
      "remote-groups": roles,
      "x-request-id": "req-0001-abcd",
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
}

function params<T>(value: T): { params: Promise<T> } {
  return { params: Promise.resolve(value) };
}

function sentHeader(name: string, index = 0): string | null {
  return new Headers(calls[index]?.init?.headers as HeadersInit).get(name);
}

function sentBody(index = 0): Record<string, unknown> {
  return JSON.parse(String(calls[index]?.init?.body ?? "{}")) as Record<string, unknown>;
}

beforeEach(() => {
  process.env["API_INTERNAL_URL"] = API;
  process.env["TRUSTED_PROXY_CIDRS"] = TRUSTED;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("the admin reads", () => {
  test("the registry read reaches /admin/models and carries no write key", async () => {
    stubUpstream(200, []);
    const response = await getModels(request("GET", "http://web.local/api/admin/models"));
    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/admin/models`);
    // A read carrying a write-deduplication key is a header the upstream must then interpret.
    expect(sentHeader("Idempotency-Key")).toBeNull();
  });

  test("the corpora read accepts no query parameter a caller could widen", async () => {
    stubUpstream(200, { items: [] });
    await getCorpora(
      request("GET", "http://web.local/api/admin/corpora?tenant_id=other&limit=9999"),
    );
    // The contract declares no filter, so none is forwarded - not even a rebuilt one.
    expect(calls[0]?.url).toBe(`${API}/api/v1/admin/corpora`);
  });

  test("a request without trusted forwarded identity is refused, not served", async () => {
    stubUpstream();
    const forged = new Request("http://web.local/api/admin/models", {
      headers: { "remote-user": "attacker", "x-forwarded-for": "198.51.100.4" },
    });
    const response = await getModels(forged);
    expect(response.status).toBe(401);
    expect(calls.length).toBe(0);
  });
});

describe("mapping a corpus is what lifts corpus_blocked", () => {
  test("a valid mapping forwards exactly one field to the named resource", async () => {
    stubUpstream(200, { corpus_id: CORPUS, document_type: "invoice", active: true });
    const response = await putCorpus(
      request("PUT", `http://web.local/api/admin/corpora/${CORPUS}`, {
        document_type: "invoice",
      }),
      params({ corpusId: CORPUS }),
    );

    expect(response.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/admin/corpora/${CORPUS}`);
    expect(calls[0]?.init?.method).toBe("PUT");
    expect(sentBody()).toEqual({ document_type: "invoice" });
  });

  test("no Idempotency-Key is sent: PUT names the resource and the API requires none", async () => {
    stubUpstream(200, {});
    await putCorpus(
      request("PUT", `http://web.local/api/admin/corpora/${CORPUS}`, {
        document_type: "invoice",
      }),
      params({ corpusId: CORPUS }),
    );
    expect(sentHeader("Idempotency-Key")).toBeNull();
  });

  test("the body is rebuilt from an allowlist, so an unpublished field cannot ride along", async () => {
    stubUpstream(200, {});
    await putCorpus(
      request("PUT", `http://web.local/api/admin/corpora/${CORPUS}`, {
        document_type: "invoice",
        // `CorpusMapping` is additionalProperties:false, so each of these is either a 422 or,
        // worse, a field the contract has not published yet.
        active: true,
        tenant_id: "tenant-victim",
        corpus_id: "a-different-corpus",
        legal_basis: "consent",
      }),
      params({ corpusId: CORPUS }),
    );
    expect(sentBody()).toEqual({ document_type: "invoice" });
  });

  test("a corpus id outside the API's own alphabet never reaches upstream", async () => {
    for (const corpusId of [
      "..",
      "a/../b",
      "with space",
      // The API's `CorpusId` forbids `.` even though the looser `isId` would allow it.
      "dot.separated",
      "semi;colon",
      "",
      "a".repeat(65),
    ]) {
      stubUpstream(200, {});
      const response = await putCorpus(
        request("PUT", "http://web.local/api/admin/corpora/x", { document_type: "invoice" }),
        params({ corpusId }),
      );
      expect(response.status, `corpus id ${JSON.stringify(corpusId)}`).toBe(400);
      expect(calls.length, `corpus id ${JSON.stringify(corpusId)}`).toBe(0);
    }
  });

  test("a document type outside ^[a-z0-9_]{1,64}$ is refused before any call", async () => {
    for (const documentType of [
      // The register of legal bases is keyed by a lower-case code.
      "Invoice",
      "in-voice",
      "in voice",
      "",
      "a".repeat(65),
      42,
      null,
      { nested: "object" },
    ]) {
      stubUpstream(200, {});
      const response = await putCorpus(
        request("PUT", `http://web.local/api/admin/corpora/${CORPUS}`, {
          document_type: documentType,
        }),
        params({ corpusId: CORPUS }),
      );
      expect(response.status, `type ${JSON.stringify(documentType)}`).toBe(400);
      expect(calls.length, `type ${JSON.stringify(documentType)}`).toBe(0);
    }
  });

  test("a withdrawal sends no body and is not retried", async () => {
    stubUpstream(500, {});
    const response = await deleteCorpus(
      request("DELETE", `http://web.local/api/admin/corpora/${CORPUS}`),
      params({ corpusId: CORPUS }),
    );
    expect(response.status).toBe(500);
    expect(calls[0]?.init?.method).toBe("DELETE");
    expect(calls[0]?.init?.body).toBeUndefined();
    // One attempt only: the API logs the actor who changed a corpus's governance, so a replay is
    // a second line in that journal for one human decision.
    expect(calls.length).toBe(1);
  });
});

describe("activating a provider is a recorded instruction, not a toggle", () => {
  const PROVIDER = "acme-cloud";
  const ENDPOINT = "https://api.acme.example/v1";

  function activation(extra: Record<string, unknown> = {}) {
    return { mode: "A_local", acknowledged: true, ...extra };
  }

  test("an activation without the acknowledgement is refused before any call", async () => {
    for (const acknowledged of [undefined, false, "true", 1, null]) {
      stubUpstream(200, {});
      const body: Record<string, unknown> = { mode: "A_local" };
      if (acknowledged !== undefined) body["acknowledged"] = acknowledged;
      const response = await putProvider(
        request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, body),
        params({ providerId: PROVIDER }),
      );
      expect(response.status, `acknowledged ${JSON.stringify(acknowledged)}`).toBe(400);
      expect(calls.length).toBe(0);
    }
  });

  test("the four audit-trail fields are never forwarded, even when the client sends them", async () => {
    stubUpstream(200, {});
    await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
        ...activation(),
        // A browser asserting who confirmed an activation, when, or a hash of what it claims to
        // have displayed would be the record attesting to itself.
        active: true,
        confirmed_by: "someone-else",
        confirmed_at: "1999-01-01T00:00:00Z",
        displayed_text_hash: "deadbeef",
      }),
      params({ providerId: PROVIDER }),
    );
    const body = sentBody();
    expect(body["active"]).toBeUndefined();
    expect(body["confirmed_by"]).toBeUndefined();
    expect(body["confirmed_at"]).toBeUndefined();
    expect(body["displayed_text_hash"]).toBeUndefined();
    // And the UI-integrity flag stays in the BFF: the API has no field for it.
    expect(body["acknowledged"]).toBeUndefined();
  });

  test("a client-chosen tenant_id is discarded, not forwarded", async () => {
    stubUpstream(200, {});
    await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
        ...activation(),
        tenant_id: "tenant-victim",
      }),
      params({ providerId: PROVIDER }),
    );
    // The API overwrites it from its own context; a client value must never be the one sent.
    expect(sentBody()["tenant_id"]).not.toBe("tenant-victim");
  });

  test("the provider id comes from the path, never from the body", async () => {
    stubUpstream(200, {});
    await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
        ...activation(),
        provider_id: "a-different-provider",
      }),
      params({ providerId: PROVIDER }),
    );
    expect(sentBody()["provider_id"]).toBe(PROVIDER);
    expect(calls[0]?.url).toBe(`${API}/api/v1/admin/providers/${PROVIDER}`);
  });

  test("both authorisation flags default to false and are never inferred", async () => {
    stubUpstream(200, {});
    await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, activation()),
      params({ providerId: PROVIDER }),
    );
    const body = sentBody();
    // Unknown sensitivity is treated as Sensitive, so the safe default is that it does not leave.
    expect(body["external_sensitive_authorised"]).toBe(false);
    expect(body["dpa_on_file"]).toBe(false);
  });

  test("a non-HTTPS or credential-bearing endpoint never reaches the SSRF gate", async () => {
    for (const endpoint of [
      "http://api.acme.example/v1",
      "ftp://api.acme.example/v1",
      "file:///etc/passwd",
      // A key in the URL is a credential in a field a browser posted.
      "https://user:secret@api.acme.example/v1",
      "https://:secret@api.acme.example/v1",
      "not-a-url",
      `https://api.acme.example/${"a".repeat(2100)}`,
    ]) {
      stubUpstream(200, {});
      const response = await putProvider(
        request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
          ...activation({ mode: "B_tenant_provider" }),
          endpoint_url: endpoint,
        }),
        params({ providerId: PROVIDER }),
      );
      expect(response.status, `endpoint ${endpoint.slice(0, 40)}`).toBe(400);
      expect(calls.length, `endpoint ${endpoint.slice(0, 40)}`).toBe(0);
    }
  });

  test("a remote mode with no endpoint is refused, and the local mode needs none", async () => {
    for (const mode of ["B_tenant_provider", "C_platform_key"]) {
      stubUpstream(200, {});
      const response = await putProvider(
        request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, activation({ mode })),
        params({ providerId: PROVIDER }),
      );
      expect(response.status, mode).toBe(400);
      expect(calls.length).toBe(0);
    }

    stubUpstream(200, {});
    const local = await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, activation()),
      params({ providerId: PROVIDER }),
    );
    expect(local.status).toBe(200);
    expect(sentBody()["endpoint_url"]).toBeUndefined();
  });

  test("a mode outside the contract's three is refused: there is no fourth and no fallback", async () => {
    for (const mode of ["D_automatic", "auto", "a_local", "", null, 3]) {
      stubUpstream(200, {});
      const response = await putProvider(
        request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
          acknowledged: true,
          mode,
        }),
        params({ providerId: PROVIDER }),
      );
      expect(response.status, `mode ${JSON.stringify(mode)}`).toBe(400);
      expect(calls.length).toBe(0);
    }
  });

  test("an out-of-range retention is refused rather than clamped", async () => {
    // `NaN` and `Infinity` are deliberately absent: `JSON.stringify` turns both into `null`, so
    // a handler can never observe them. Asserting a 400 for them passed only by accident of the
    // null branch below, which is a different rule; the honest list is the representable values.
    for (const retention of [-1, 1.5, 36_501, "30", true, [30]]) {
      stubUpstream(200, {});
      const response = await putProvider(
        request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
          ...activation(),
          retention_days: retention,
        }),
        params({ providerId: PROVIDER }),
      );
      expect(response.status, `retention ${JSON.stringify(retention)}`).toBe(400);
      expect(calls.length, `retention ${JSON.stringify(retention)}`).toBe(0);
    }
  });

  test("an undeclared retention is omitted, not forwarded as a guessed number", async () => {
    // `retention_days` is `[integer, "null"]`: "not declared" is a legitimate value and must not
    // become a 0, which would claim the provider keeps nothing.
    for (const retention of [null, undefined]) {
      stubUpstream(200, {});
      const body: Record<string, unknown> = { ...activation() };
      if (retention !== undefined) body["retention_days"] = retention;
      const response = await putProvider(
        request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, body),
        params({ providerId: PROVIDER }),
      );
      expect(response.status).toBe(200);
      expect(sentBody()["retention_days"], `retention ${String(retention)}`).toBeUndefined();
    }
  });

  test("a valid remote activation forwards the endpoint and the pinned governance", async () => {
    stubUpstream(200, {});
    await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, {
        ...activation({ mode: "B_tenant_provider" }),
        endpoint_url: ENDPOINT,
        region: "eu-west-1",
        retention_days: 0,
        dpa_on_file: true,
        external_sensitive_authorised: true,
      }),
      params({ providerId: PROVIDER }),
    );
    expect(sentBody()).toEqual({
      provider_id: PROVIDER,
      tenant_id: "tenant-resolved-server-side",
      mode: "B_tenant_provider",
      endpoint_url: ENDPOINT,
      dpa_on_file: true,
      external_sensitive_authorised: true,
      region: "eu-west-1",
      retention_days: 0,
    });
  });

  test("neither write is retried, and no write carries an idempotency key", async () => {
    stubUpstream(503, {});
    await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, activation()),
      params({ providerId: PROVIDER }),
    );
    expect(calls.length).toBe(1);
    expect(sentHeader("Idempotency-Key")).toBeNull();

    stubUpstream(503, {});
    await deleteProvider(
      request("DELETE", `http://web.local/api/admin/providers/${PROVIDER}`),
      params({ providerId: PROVIDER }),
    );
    expect(calls.length).toBe(1);
    expect(sentHeader("Idempotency-Key")).toBeNull();
  });

  test("a malformed provider id is refused before any call", async () => {
    for (const providerId of ["..", "a/b", "with space", "", "a".repeat(65), "dot.ted"]) {
      stubUpstream(200, {});
      const response = await deleteProvider(
        request("DELETE", "http://web.local/api/admin/providers/x"),
        params({ providerId }),
      );
      expect(response.status, `provider ${JSON.stringify(providerId)}`).toBe(400);
      expect(calls.length).toBe(0);
    }
  });

  test("an upstream failure body never reaches the caller", async () => {
    // The API's own prose, a stack, or an echoed field would all be content on a screen.
    stubUpstream(422, {
      code: "validation_failed",
      correlation_id: "req-0001-abcd",
      retryable: false,
      message: "endpoint 10.0.0.5 is a private address",
      detail: { field: "endpoint_url", value: "https://10.0.0.5" },
    });
    const response = await putProvider(
      request("PUT", `http://web.local/api/admin/providers/${PROVIDER}`, activation()),
      params({ providerId: PROVIDER }),
    );
    const text = await response.text();
    expect(response.status).toBe(422);
    expect(text).toContain("validation_failed");
    expect(text).toContain("message_key");
    expect(text).not.toContain("10.0.0.5");
    expect(text).not.toContain("private address");
    expect(text).not.toContain("detail");
  });
});
