import { call } from "@/lib/bff/client";
import { badRequest, isUuid, respond, withSessionAndParams } from "@/lib/bff/route";
import type { RightsRequestState } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ requestId: string }>(async (session, params) => {
  if (!isUuid(params.requestId)) return badRequest(session.correlationId);
  // The per-store checklist comes through as the API reports it: a store the API cannot verify
  // keeps the request open here too. The BFF never rounds an unverifiable store up to done.
  return respond(
    await call<RightsRequestState>({
      session,
      path: `/privacy/rights-requests/${params.requestId}`,
    }),
    session.correlationId,
  );
});
