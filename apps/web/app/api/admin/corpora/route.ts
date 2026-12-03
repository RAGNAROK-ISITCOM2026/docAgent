import { call } from "@/lib/bff/client";
import { respond, withSession } from "@/lib/bff/route";
import type { CorpusMappingPage } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * Every corpus-to-document-type mapping this tenant has, active or withdrawn.
 *
 * Both are returned on purpose: "never configured" and "configured, then withdrawn" are
 * different facts about a tenant, and only the second has an audit trail. The list is also the
 * only place a surface can say *why* an upload is being refused — an unmapped corpus fails
 * closed with `corpus_blocked`, which is correct behaviour rather than a defect to hide.
 *
 * No query parameter is accepted: the contract declares no filter, and the tenant scope lives in
 * the API's own SQL rather than in a parameter a caller could widen.
 */
export const GET = withSession(async (session) =>
  respond(
    await call<CorpusMappingPage>({ session, path: "/admin/corpora" }),
    session.correlationId,
  ),
);
