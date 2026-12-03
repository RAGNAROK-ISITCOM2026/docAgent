import { call } from "@/lib/bff/client";
import { badRequest, respond, withSessionAndParams } from "@/lib/bff/route";
import { PROVIDER_MODE_VALUES, isOneOf, type Activation } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/** `ResourceId`. A provider is named by the registry, so the id is a code, never a URL. */
const RESOURCE_ID = /^[A-Za-z0-9_-]{1,64}$/;
/** `Activation.region`, a code from the provider's own vocabulary. */
const REGION = /^[A-Za-z0-9_.-]{1,64}$/;

/**
 * `Activation.tenant_id` is `required` in the request body, but the tenant is never the caller's
 * to choose: the API overwrites it with `context.tenant_id` before anything is stored
 * (`llm/router.py: activate_provider`). The browser is never given a tenant id either — `Session`
 * carries a user id, roles and a correlation id, and nothing else.
 *
 * So a placeholder satisfies the schema, and it is a constant rather than anything read off the
 * request: a client-supplied tenant id in a tenant-scoped write has the shape of a cross-tenant
 * bug even when the server discards it. The real fix belongs in the contract — logged in
 * handoff.md under W6 — which is to make the field server-derived like every other tenant scope.
 */
const TENANT_PLACEHOLDER = "tenant-resolved-server-side";

/**
 * Checks that a tenant-supplied endpoint is well formed before it is forwarded. This is NOT the
 * SSRF decision: the API owns that (`llm/endpoints.py: validate_endpoint` refuses private,
 * loopback and metadata addresses and re-resolves DNS and redirects). Duplicating that judgement
 * here would create a second, weaker copy of it. This refuses only what is obviously not an
 * endpoint, so an unusable value never reaches the gate at all.
 */
function isWellFormedEndpoint(value: string): boolean {
  if (value.length > 2048) return false;
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  // HTTPS only, and no credentials in the URL: a key belongs in the server's own custody, never
  // in a field a surface posts.
  if (url.protocol !== "https:") return false;
  return url.username.length === 0 && url.password.length === 0;
}

/**
 * Activates a provider for this tenant.
 *
 * `PUT`, so no `Idempotency-Key` — the caller names the resource. Four declared fields of
 * `Activation` are deliberately NOT forwarded: `active`, `confirmed_by`, `confirmed_at` and
 * `displayed_text_hash` are the audit trail of the instruction and the API assigns all four
 * itself. A browser asserting who confirmed an activation, when, or a hash of what it claims to
 * have displayed would be the record attesting to itself.
 *
 * There is no API-key field here because the contract has none: `Activation` is
 * `additionalProperties: false` and the API model is `extra="forbid"`. A provider credential has
 * no field to travel in, so the UI never collects one and this route could not forward one.
 */
export const PUT = withSessionAndParams<{ providerId: string }>(
  async (session, params, request) => {
    if (!RESOURCE_ID.test(params.providerId)) return badRequest(session.correlationId);

    let body: unknown;
    try {
      body = await request.json();
    } catch {
      return badRequest(session.correlationId);
    }
    if (typeof body !== "object" || body === null) return badRequest(session.correlationId);
    const input = body as Record<string, unknown>;

    const mode = input["mode"];
    if (!isOneOf(PROVIDER_MODE_VALUES, mode)) return badRequest(session.correlationId);

    // The surface must have shown the warning and had it acknowledged. This is a UI-integrity
    // check, not the authorization — the API decides that — but an activation arriving without
    // the acknowledgement did not come from the consent screen, and the honest answer to that is
    // a refusal rather than a quietly activated provider.
    if (input["acknowledged"] !== true) return badRequest(session.correlationId);

    const endpointUrl = input["endpoint_url"];
    const hasEndpoint = typeof endpointUrl === "string" && endpointUrl.length > 0;
    if (hasEndpoint && !isWellFormedEndpoint(endpointUrl)) {
      return badRequest(session.correlationId);
    }
    // A remote mode without an endpoint is refused upstream anyway; refusing here means the
    // operator is told which field is wrong instead of reading a 422 with no shape.
    if (mode !== "A_local" && !hasEndpoint) return badRequest(session.correlationId);

    const region = input["region"];
    if (region !== undefined && region !== null) {
      if (typeof region !== "string" || !REGION.test(region)) {
        return badRequest(session.correlationId);
      }
    }

    const retentionDays = input["retention_days"];
    if (retentionDays !== undefined && retentionDays !== null) {
      if (
        typeof retentionDays !== "number" ||
        !Number.isInteger(retentionDays) ||
        retentionDays < 0 ||
        retentionDays > 36_500
      ) {
        return badRequest(session.correlationId);
      }
    }

    const payload = {
      provider_id: params.providerId,
      tenant_id: TENANT_PLACEHOLDER,
      mode,
      ...(hasEndpoint ? { endpoint_url: endpointUrl } : {}),
      // Both default to false and are only ever raised by an explicit act of the operator.
      // `external_sensitive_authorised` in particular: unknown sensitivity is treated as
      // Sensitive, so the safe default is that Sensitive content does not leave.
      dpa_on_file: input["dpa_on_file"] === true,
      external_sensitive_authorised: input["external_sensitive_authorised"] === true,
      ...(typeof region === "string" ? { region } : {}),
      ...(typeof retentionDays === "number" ? { retention_days: retentionDays } : {}),
    } as Activation;

    return respond(
      await call<Activation>({
        session,
        path: `/admin/providers/${params.providerId}`,
        method: "PUT",
        json: payload,
        // No transport retry: every accepted activation appends to the audit journal, and this
        // layer cannot tell a timeout from a write that was recorded.
        idempotent: false,
      }),
      session.correlationId,
    );
  },
);

/**
 * Deactivates a provider. It stops all new sends; it does not recall anything already sent, and
 * the surface says exactly that rather than implying a withdrawal is a retraction.
 */
export const DELETE = withSessionAndParams<{ providerId: string }>(async (session, params) => {
  if (!RESOURCE_ID.test(params.providerId)) return badRequest(session.correlationId);

  return respond(
    await call<Activation>({
      session,
      path: `/admin/providers/${params.providerId}`,
      method: "DELETE",
      idempotent: false,
    }),
    session.correlationId,
  );
});
