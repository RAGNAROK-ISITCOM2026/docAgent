import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSessionAndParams } from "@/lib/bff/route";
import type { RightsRequestState } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ requestId: string }>(async (session, params) => {
  // Opaque id, per ADR 0019: the API mints `job-`/`run-`-prefixed ids, which the uuid
  // shape refused. `isId` still validates, so a malformed id never reaches upstream.
  if (!isId(params.requestId)) return badRequest(session.correlationId);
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
