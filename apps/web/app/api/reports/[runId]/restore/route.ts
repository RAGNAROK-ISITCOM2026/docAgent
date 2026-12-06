import { call } from "@/lib/bff/client";
import { DECIDING_ROLES, parseRestoreBody } from "@/lib/bff/report-patch";
import { badRequest, isId, refuse, respond, withSessionAndParams } from "@/lib/bff/route";
import type { ReportVersion } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * Restores an earlier report version by appending a copy of it (`POST /reports/{run_id}/restore`).
 * Never a rewind: the superseded version stays readable in the history.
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
  const payload = parseRestoreBody(input);
  if (payload === null) return badRequest(session.correlationId);

  return respond(
    await call<ReportVersion>({
      session,
      path: `/reports/${params.runId}/restore`,
      method: "POST",
      json: payload,
      clientKey: input["idempotency_key"],
      idempotent: true,
    }),
    session.correlationId,
  );
});
