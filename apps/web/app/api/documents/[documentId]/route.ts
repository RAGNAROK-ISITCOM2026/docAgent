import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSessionAndParams } from "@/lib/bff/route";
import type { Document } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSessionAndParams<{ documentId: string }>(async (session, params) => {
  if (!isId(params.documentId)) return badRequest(session.correlationId);
  // 404 covers both "absent" and "not yours": a 403 here would confirm existence across a
  // tenant boundary. The API already does this; the BFF does not soften it.
  return respond(
    await call<Document>({ session, path: `/documents/${params.documentId}` }),
    session.correlationId,
  );
});
