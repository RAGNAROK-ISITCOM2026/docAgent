import "./server-only";
import { trustedProxyCidrs } from "./env";
import { isInAnyCidr } from "./net/cidr";

// The four headers edge-auth is allowed to assert (apps/edge-auth/policy/header-allowlist.md).
// Anything else claiming to carry identity is a forgery by definition.
const REMOTE_USER = "remote-user";
const REMOTE_GROUPS = "remote-groups";
const REMOTE_EMAIL_HASH = "remote-email-hash";
const REQUEST_ID = "x-request-id";

export const ROLES = [
  "platform_admin",
  "tenant_admin",
  "editor",
  "reviewer",
  "reader",
  "auditor",
] as const;
export type Role = (typeof ROLES)[number];

function isRole(value: string): value is Role {
  return (ROLES as readonly string[]).includes(value);
}

export type Session = {
  readonly userId: string;
  /** Groups are an input to authorization, never a decision. The API decides. */
  readonly roles: readonly Role[];
  readonly correlationId: string;
  /** Present only server-side. Never serialised to the browser. */
  readonly emailHash: string | undefined;
};

/**
 * The rightmost X-Forwarded-For hop is the one the proxy itself appended, so it is the only
 * entry a client cannot choose. web is also bound to the internal network and its port is
 * never published, which is the primary boundary; this is the second one.
 */
function peerIsTrustedProxy(headers: Headers): boolean {
  const cidrs = trustedProxyCidrs();
  if (cidrs.length === 0) return false;
  const chain = (headers.get("x-forwarded-for") ?? "").split(",");
  const peer = chain.at(-1);
  return isInAnyCidr(peer, cidrs);
}

function newCorrelationId(): string {
  return crypto.randomUUID();
}

/** Opaque user ids only: 64 chars of an unambiguous alphabet, never an email or a name. */
const USER_ID = /^[A-Za-z0-9_.@:-]{1,64}$/;
const CORRELATION_ID = /^[A-Za-z0-9_-]{8,64}$/;

export type SessionResult =
  | { readonly kind: "authenticated"; readonly session: Session }
  | { readonly kind: "unauthenticated"; readonly correlationId: string; readonly reason: string };

/**
 * Reads identity from the request on every call. There is no cached session object and no
 * client-supplied override: a request whose identity headers did not come from the trusted
 * proxy is unauthenticated, and is rejected rather than merely ignored.
 */
export function readSession(headers: Headers): SessionResult {
  const rawCorrelation = headers.get(REQUEST_ID);
  const correlationId =
    rawCorrelation && CORRELATION_ID.test(rawCorrelation) ? rawCorrelation : newCorrelationId();

  if (!peerIsTrustedProxy(headers)) {
    return { kind: "unauthenticated", correlationId, reason: "untrusted_peer" };
  }

  const userId = headers.get(REMOTE_USER);
  if (!userId || !USER_ID.test(userId)) {
    return { kind: "unauthenticated", correlationId, reason: "missing_identity" };
  }

  const roles = (headers.get(REMOTE_GROUPS) ?? "")
    .split(",")
    .map((group) => group.trim())
    .filter(isRole);

  const emailHash = headers.get(REMOTE_EMAIL_HASH) ?? undefined;

  return {
    kind: "authenticated",
    session: { userId, roles, correlationId, emailHash },
  };
}

/** The only session shape a client component may receive. No email hash, no raw group string. */
export type Viewer = {
  readonly roles: readonly Role[];
  readonly can: {
    readonly upload: boolean;
    readonly run: boolean;
    readonly review: boolean;
    readonly export: boolean;
    /** Accept/reject report sections and restore a version: `POST /reports/{run_id}/patch`
     *  and `/restore`, which `jobs/patches.py` grants to editor, reviewer and tenant_admin. */
    readonly patch: boolean;
    /**
     * Tenant configuration: the corpus-to-document-type mapping and provider activation.
     * `tenant_admin` alone, with no `platform_admin` fallback — the API refuses that role
     * (`llm/router.py` and `documents/corpora.py` both `require_roles(TENANT_ADMIN)`) because an
     * operator must not decide which legal basis governs another party's corpus.
     */
    readonly admin: boolean;
  };
};

/**
 * UI affordance flags, not an authorisation source. The API re-decides every action; hiding a
 * button is a courtesy, never a control.
 */
export function toViewer(session: Session): Viewer {
  const has = (role: Role) => session.roles.includes(role);
  return {
    roles: session.roles,
    can: {
      upload: has("editor") || has("tenant_admin"),
      run: has("editor") || has("tenant_admin"),
      review: has("reviewer") || has("tenant_admin"),
      export: has("reviewer") || has("tenant_admin"),
      patch: has("editor") || has("reviewer") || has("tenant_admin"),
      admin: has("tenant_admin"),
    },
  };
}
