import { call } from "@/lib/bff/client";
import { badRequest, isUuid, respond, withSessionAndParams } from "@/lib/bff/route";
import type { Run } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ runId: string }>(async (session, params) => {
  if (!isUuid(params.runId)) return badRequest(session.correlationId);
  return respond(
    await call<Run>({ session, path: `/runs/${params.runId}` }),
    session.correlationId,
  );
});
