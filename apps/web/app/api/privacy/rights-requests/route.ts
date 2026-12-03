import { call } from "@/lib/bff/client";
import { badRequest, respond, withSession } from "@/lib/bff/route";
import {
  RIGHTS_KIND_VALUES,
  RIGHTS_SCOPE_VALUES,
  isOneOf,
  type RightsRequest,
  type RightsRequestState,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

const ID = /^[A-Za-z0-9_.:-]{1,64}$/;
// A pseudonymous reference only. An `@` is how an email address gets into a rights request.
const SUBJECT_REF = /^[A-Za-z0-9_.:-]{1,64}$/;

export const GET = withSession(async (session) =>
  respond(
    await call<RightsRequestState[]>({ session, path: "/privacy/rights-requests" }),
    session.correlationId,
  ),
);

export const POST = withSession(async (session, request) => {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest(session.correlationId);
  }
  if (typeof body !== "object" || body === null) return badRequest(session.correlationId);
  const input = body as Record<string, unknown>;

  const kind = input["kind"];
  const scope = input["scope"];
  if (!isOneOf(RIGHTS_KIND_VALUES, kind)) return badRequest(session.correlationId);
  if (!isOneOf(RIGHTS_SCOPE_VALUES, scope)) return badRequest(session.correlationId);

  const documentId = input["document_id"];
  const subjectRef = input["subject_ref"];

  // A document-scoped request needs a document; a subject-scoped one needs a reference. A
  // request that identifies nothing would be impossible to prove complete.
  if (scope === "document" && !(typeof documentId === "string" && ID.test(documentId))) {
    return badRequest(session.correlationId);
  }
  if (scope === "subject" && !(typeof subjectRef === "string" && SUBJECT_REF.test(subjectRef))) {
    return badRequest(session.correlationId);
  }

  const payload = {
    kind,
    scope,
    ...(typeof documentId === "string" && ID.test(documentId) ? { document_id: documentId } : {}),
    ...(typeof subjectRef === "string" && SUBJECT_REF.test(subjectRef)
      ? { subject_ref: subjectRef }
      : {}),
  } as RightsRequest;

  return respond(
    await call<RightsRequestState>({
      session,
      path: "/privacy/rights-requests",
      method: "POST",
      json: payload,
    }),
    session.correlationId,
  );
});
