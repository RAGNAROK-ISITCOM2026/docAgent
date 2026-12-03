import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSessionAndParams } from "@/lib/bff/route";
import type { Job } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ jobId: string }>(async (session, params) => {
  // Opaque id, per ADR 0019: the API mints `job-`/`run-`-prefixed ids, which the uuid
  // shape refused. `isId` still validates, so a malformed id never reaches upstream.
  if (!isId(params.jobId)) return badRequest(session.correlationId);
  return respond(
    await call<Job>({ session, path: `/jobs/${params.jobId}` }),
    session.correlationId,
  );
});
