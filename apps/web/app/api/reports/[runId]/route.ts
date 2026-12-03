import { call } from "@/lib/bff/client";
import { badRequest, isUuid, respond, withSessionAndParams } from "@/lib/bff/route";
import type { Report } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ runId: string }>(async (session, params) => {
  if (!isUuid(params.runId)) return badRequest(session.correlationId);
  // Sections come back as the API produced them, `unsupported` included. The BFF never drops a
  // gap, never merges sections and never substitutes prose for a missing one.
  return respond(
    await call<Report>({ session, path: `/reports/${params.runId}` }),
    session.correlationId,
  );
});
