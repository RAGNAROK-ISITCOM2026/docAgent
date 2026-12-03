import { call } from "@/lib/bff/client";
import { badRequest, isUuid, respond, withSessionAndParams } from "@/lib/bff/route";
import type { Job } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ jobId: string }>(async (session, params) => {
  if (!isUuid(params.jobId)) return badRequest(session.correlationId);
  return respond(
    await call<Job>({ session, path: `/jobs/${params.jobId}` }),
    session.correlationId,
  );
});
