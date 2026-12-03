import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSessionAndParams } from "@/lib/bff/route";
import type { Run } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ runId: string }>(async (session, params) => {
  // Opaque id, per ADR 0019: the API mints `job-`/`run-`-prefixed ids, which the uuid
  // shape refused. `isId` still validates, so a malformed id never reaches upstream.
  if (!isId(params.runId)) return badRequest(session.correlationId);
  return respond(
    await call<Run>({ session, path: `/runs/${params.runId}` }),
    session.correlationId,
  );
});
