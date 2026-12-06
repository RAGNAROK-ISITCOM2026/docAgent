import { call } from "@/lib/bff/client";
import { DECIDING_ROLES, parsePatchBody } from "@/lib/bff/report-patch";
import { badRequest, isId, refuse, respond, withSessionAndParams } from "@/lib/bff/route";
import type { ReportVersion } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * Records accept/reject decisions on report sections: `POST /reports/{run_id}/patch`, which
 * appends a new version. The body is rebuilt from the contract vocabulary (`parsePatchBody`), so
 * nothing a client adds - text, citations - can reach the API through this route.
 */
export const POST = withSessionAndParams<{ runId: string }>(async (session, params, request) => {
  if (!isId(params.runId)) return badRequest(session.correlationId);
  if (!DECIDING_ROLES.some((role) => session.roles.includes(role))) {
    return refuse("authorization_denied", 403, session.correlationId);
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest(session.correlationId);
  }
  if (typeof body !== "object" || body === null) return badRequest(session.correlationId);
  const input = body as Record<string, unknown>;
  const payload = parsePatchBody(input);
  if (payload === null) return badRequest(session.correlationId);

  return respond(
    await call<ReportVersion>({
      session,
      path: `/reports/${params.runId}/patch`,
      method: "POST",
      json: payload,
      clientKey: input["idempotency_key"],
      // Safe to retry: the API deduplicates on the Idempotency-Key `call` derives from the
      // client key, and a stale `base_version` is a 409, never a second version.
      idempotent: true,
    }),
    session.correlationId,
  );
});
