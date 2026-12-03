import "../server-only";
import { createHash } from "node:crypto";
import type { Session } from "../session";

// Exactly what the API needs to identify the caller, and nothing else. An inbound header that
// is not on this list is dropped: forwarding the whole request would relay a client-chosen
// `Authorization`, cookie or `Remote-*` value into the trust boundary.
export function outboundIdentity(session: Session): Headers {
  const headers = new Headers();
  headers.set("Remote-User", session.userId);
  if (session.roles.length > 0) headers.set("Remote-Groups", session.roles.join(","));
  if (session.emailHash) headers.set("Remote-Email-Hash", session.emailHash);
  headers.set("X-Request-Id", session.correlationId);
  headers.set("Accept", "application/json");
  return headers;
}

/** A surface-supplied key. Shaped, bounded, and never trusted as the final header value. */
const CLIENT_KEY = /^[A-Za-z0-9_.:-]{1,128}$/;

/** Mirrors the API's own `request_hash`: sorted keys, no spaces, so equivalent bodies agree. */
function canonical(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value) ?? "null";
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  const entries = Object.entries(value as Record<string, unknown>)
    .filter(([, v]) => v !== undefined)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(",")}}`;
}

/**
 * `Idempotency-Key` for a write.
 *
 * This is NOT folded into `outboundIdentity` even though every write goes through that helper
 * too: `outboundIdentity` also serves every GET, and a read carrying a write-deduplication key
 * is a header the upstream then has to decide what to do with. A separate helper also keeps the
 * "exactly the four edge-auth headers plus Accept" assertion on reads intact, which is the
 * assertion that says a cookie or an Authorization value never leaves here.
 *
 * The API requires the header on `POST /jobs`, `POST /exports` and
 * `POST /privacy/rights-requests` (`core/deps.py: require_idempotency_key`) and deduplicates on
 * `(tenant_id, route, key)`, storing a hash of the body so the same key with a different body is
 * a `conflict` rather than the wrong replay. Two properties follow from that, and the derivation
 * below is what provides them:
 *
 *  - **Stable across a retry of the same logical write.** A key minted per attempt would make a
 *    double-clicked approve two approvals, which is the entire point of the header. A surface
 *    that mints its key once per pending submission fixes the identity itself; a surface that
 *    supplies none falls back to the write's own content, so a resubmit of an identical body
 *    replays instead of acting twice.
 *  - **Distinct per write.** Nothing is derived from the session alone: every write in a session
 *    would then collide on one key and only the first would ever be applied.
 *
 * The user id is hashed in because the upstream store is scoped by tenant and route but not by
 * user: without it, two users of one tenant who happened to send the same key would replay each
 * other's response.
 */
export function writeIdempotencyKey(options: {
  readonly session: Session;
  /** Method and upstream path, e.g. `POST /jobs` — the same route string the API keys on. */
  readonly route: string;
  /** The body actually forwarded, used only when the surface supplied no key. */
  readonly payload?: unknown;
  readonly clientKey?: unknown;
}): string {
  const material =
    typeof options.clientKey === "string" && CLIENT_KEY.test(options.clientKey)
      ? `k|${options.clientKey}`
      : `p|${canonical(options.payload ?? null)}`;
  // A digest, so nothing from the body is legible in a header: the fallback material can contain
  // the user's own question, and the API already hashes the same payload on its side.
  const digest = createHash("sha256")
    .update(`${options.session.userId}|${options.route}|${material}`)
    .digest("hex");
  return `w-${digest}`;
}

/**
 * Query parameters are rebuilt from an allowlist, never forwarded wholesale: a passthrough
 * would let a client inject an upstream filter the surface never offered.
 */
export function pickQuery(
  source: URLSearchParams,
  allowed: readonly string[],
): URLSearchParams {
  const out = new URLSearchParams();
  for (const name of allowed) {
    const value = source.get(name);
    if (value !== null && value.length > 0 && value.length <= 512) out.set(name, value);
  }
  return out;
}
