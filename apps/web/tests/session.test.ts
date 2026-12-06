import { beforeEach, describe, expect, test } from "bun:test";
import { readSession, toViewer, ROLES } from "../lib/session.ts";

const TRUSTED = "10.1.0.0/16";
const PROXY = "10.1.0.9";
const USER = "u-0ab12cd3";
const CORRELATION = "req-0001-abcd";

beforeEach(() => {
  process.env["TRUSTED_PROXY_CIDRS"] = TRUSTED;
});

/** A request as edge-auth would present it: identity asserted, proxy as the last XFF hop. */
function fromProxy(extra: Record<string, string> = {}, peer = PROXY): Headers {
  return new Headers({
    "x-forwarded-for": `203.0.113.7, ${peer}`,
    "remote-user": USER,
    "x-request-id": CORRELATION,
    ...extra,
  });
}

describe("trust boundary", () => {
  test("accepts identity asserted by the trusted proxy", () => {
    const result = readSession(fromProxy({ "remote-groups": "editor,reviewer" }));
    expect(result.kind).toBe("authenticated");
    if (result.kind !== "authenticated") return;
    expect(result.session.userId).toBe(USER);
    expect(result.session.roles).toEqual(["editor", "reviewer"]);
    expect(result.session.correlationId).toBe(CORRELATION);
  });

  test("a forged Remote-User from an untrusted peer is refused, not ignored", () => {
    // The whole attack: a client sets its own Remote-User and reaches web directly.
    const result = readSession(fromProxy({}, "198.51.100.4"));
    expect(result.kind).toBe("unauthenticated");
    if (result.kind !== "unauthenticated") return;
    expect(result.reason).toBe("untrusted_peer");
  });

  test("a request with no X-Forwarded-For at all is unauthenticated", () => {
    const result = readSession(new Headers({ "remote-user": USER }));
    expect(result.kind).toBe("unauthenticated");
  });

  test("only the rightmost hop counts - a spoofed chain cannot promote itself", () => {
    // A client prepending a trusted-looking address must not become trusted.
    const headers = new Headers({
      "x-forwarded-for": `${PROXY}, 198.51.100.4`,
      "remote-user": USER,
    });
    expect(readSession(headers).kind).toBe("unauthenticated");
  });

  test("an empty TRUSTED_PROXY_CIDRS trusts nothing - fail closed", () => {
    process.env["TRUSTED_PROXY_CIDRS"] = "";
    expect(readSession(fromProxy()).kind).toBe("unauthenticated");
  });

  test("a missing TRUSTED_PROXY_CIDRS trusts nothing either", () => {
    delete process.env["TRUSTED_PROXY_CIDRS"];
    expect(readSession(fromProxy()).kind).toBe("unauthenticated");
  });

  test("a trusted peer with no identity header is still unauthenticated", () => {
    const headers = new Headers({ "x-forwarded-for": `203.0.113.7, ${PROXY}` });
    const result = readSession(headers);
    expect(result.kind).toBe("unauthenticated");
    if (result.kind !== "unauthenticated") return;
    expect(result.reason).toBe("missing_identity");
  });
});

describe("identity hygiene", () => {
  test("a malformed user id is refused rather than passed upstream", () => {
    for (const bad of ["", " ", "a".repeat(65), "u/../admin", "u;drop", "<script>", "u id"]) {
      expect(readSession(fromProxy({ "remote-user": bad })).kind).toBe("unauthenticated");
    }
  });

  test("a CRLF in an identity header cannot be constructed at all", () => {
    // Header splitting is refused by the Headers implementation itself, below our validation.
    // Asserted so a future move to a raw header map does not quietly lose the protection.
    for (const bad of ["u\nx", "u\r\nSet-Cookie: a=b"]) {
      expect(() => new Headers({ "remote-user": bad })).toThrow();
    }
  });

  test("an unknown group is dropped, never forwarded as a role", () => {
    const result = readSession(
      fromProxy({ "remote-groups": "editor,superuser,root,,  reviewer  " }),
    );
    if (result.kind !== "authenticated") throw new Error("expected authenticated");
    expect(result.session.roles).toEqual(["editor", "reviewer"]);
  });

  test("every role the project defines is accepted, and only those", () => {
    const result = readSession(fromProxy({ "remote-groups": ROLES.join(",") }));
    if (result.kind !== "authenticated") throw new Error("expected authenticated");
    expect(result.session.roles).toEqual([...ROLES]);
  });

  test("a correlation id is generated when the proxy's is absent or malformed", () => {
    for (const bad of ["", "short", "has space", "a".repeat(65)]) {
      const result = readSession(fromProxy({ "x-request-id": bad }));
      if (result.kind !== "authenticated") throw new Error("expected authenticated");
      expect(result.session.correlationId).not.toBe(bad);
      expect(result.session.correlationId.length).toBeGreaterThanOrEqual(8);
    }
  });

  test("an unauthenticated refusal still carries a correlation id, for the audit trail", () => {
    const result = readSession(new Headers({ "x-request-id": CORRELATION }));
    if (result.kind !== "unauthenticated") throw new Error("expected unauthenticated");
    expect(result.correlationId).toBe(CORRELATION);
  });
});

describe("the viewer sent to the browser", () => {
  function viewerFor(groups: string) {
    const result = readSession(fromProxy({ "remote-groups": groups, "remote-email-hash": "h-abc" }));
    if (result.kind !== "authenticated") throw new Error("expected authenticated");
    return { viewer: toViewer(result.session), session: result.session };
  }

  test("carries no user id, no email hash and no tenant", () => {
    const { viewer, session } = viewerFor("editor");
    // The email hash exists server-side and must not survive the trip to the client.
    expect(session.emailHash).toBe("h-abc");
    const serialised = JSON.stringify(viewer);
    expect(serialised).not.toContain("h-abc");
    expect(serialised).not.toContain(USER);
    expect(Object.keys(viewer).sort()).toEqual(["can", "roles"]);
  });

  test("affordances follow the role, and a reader gets none", () => {
    expect(viewerFor("reader").viewer.can).toEqual({
      upload: false,
      run: false,
      review: false,
      export: false,
      patch: false,
      admin: false,
    });
    expect(viewerFor("editor").viewer.can.upload).toBe(true);
    expect(viewerFor("reviewer").viewer.can.review).toBe(true);
    expect(viewerFor("editor").viewer.can.review).toBe(false);
    // Configuration is not a content affordance: an editor can upload and run but cannot
    // decide which legal basis governs the corpus it uploads into.
    expect(viewerFor("editor").viewer.can.admin).toBe(false);
    expect(viewerFor("tenant_admin").viewer.can.admin).toBe(true);
    // Report decisions: the three roles `jobs/patches.py` lets decide, and no other.
    expect(viewerFor("editor").viewer.can.patch).toBe(true);
    expect(viewerFor("reviewer").viewer.can.patch).toBe(true);
    expect(viewerFor("tenant_admin").viewer.can.patch).toBe(true);
    expect(viewerFor("auditor").viewer.can.patch).toBe(false);
  });

  test("platform_admin gets no tenant content affordance by default", () => {
    // Spec: platform_admin has no tenant content access without a logged, time-boxed exception.
    expect(viewerFor("platform_admin").viewer.can).toEqual({
      upload: false,
      run: false,
      review: false,
      export: false,
      patch: false,
      // Not even configuration. The API agrees: `/admin/corpora` and `/admin/providers` both
      // require `tenant_admin`, so offering the surface here would offer a refusal.
      admin: false,
    });
  });

  test("auditor reads journals, not content", () => {
    expect(viewerFor("auditor").viewer.can.upload).toBe(false);
    expect(viewerFor("auditor").viewer.can.export).toBe(false);
  });

  test("no groups at all yields no affordance", () => {
    expect(viewerFor("").viewer.roles).toEqual([]);
    expect(Object.values(viewerFor("").viewer.can).every((v) => v === false)).toBe(true);
  });
});
