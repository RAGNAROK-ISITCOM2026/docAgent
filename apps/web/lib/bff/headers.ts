import "../server-only";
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
