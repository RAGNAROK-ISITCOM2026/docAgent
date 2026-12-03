import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSessionAndParams } from "@/lib/bff/route";
import type { DocumentVersion } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ documentId: string }>(async (session, params) => {
  if (!isId(params.documentId)) return badRequest(session.correlationId);
  return respond(
    await call<DocumentVersion[]>({ session, path: `/documents/${params.documentId}/versions` }),
    session.correlationId,
  );
});
