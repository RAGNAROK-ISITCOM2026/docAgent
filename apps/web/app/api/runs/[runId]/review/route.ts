import { call } from "@/lib/bff/client";
import { badRequest, isId, refuse, respond, withSessionAndParams } from "@/lib/bff/route";
import {
  REASON_KEY_PATTERN,
  REVIEW_DECISION_VALUES,
  isOneOf,
  type ReviewDecision,
  type Run,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";


export const POST = withSessionAndParams<{ runId: string }>(async (session, params, request) => {
  // Opaque id, per ADR 0019: the API mints `job-`/`run-`-prefixed ids, which the uuid
  // shape refused. `isId` still validates, so a malformed id never reaches upstream.
  if (!isId(params.runId)) return badRequest(session.correlationId);

  // The API is the authority on the reviewer role and re-decides. Refusing here first means a
  // caller without the role never reaches the decision endpoint at all.
  // The same any-of the API applies (`api_v1.review_run`): `reviewer` or `tenant_admin`.
  if (!session.roles.includes("reviewer") && !session.roles.includes("tenant_admin")) {
    return refuse("authorization_denied", 403, session.correlationId);
  }

  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest(session.correlationId);
  }
  if (typeof body !== "object" || body === null) return badRequest(session.correlationId);
  const input = body as Record<string, unknown>;

  const decision = input["decision"];
  const reasonKey = input["reason_key"];
  if (!isOneOf(REVIEW_DECISION_VALUES, decision)) return badRequest(session.correlationId);
  // A catalogue key, not free text: a formatted reason could carry an excerpt into the journal.
  if (
    typeof reasonKey !== "string" ||
    reasonKey.length > 128 ||
    !REASON_KEY_PATTERN.test(reasonKey)
  ) {
    return badRequest(session.correlationId);
  }

  const note = input["note"];
  const payload = {
    decision,
    reason_key: reasonKey,
    // Stored by the API, never logged and never echoed back into a client log.
    ...(typeof note === "string" && note.length > 0 && note.length <= 1000 ? { note } : {}),
  } as ReviewDecision;

  return respond(
    await call<Run>({
      session,
      path: `/runs/${params.runId}/review`,
      method: "POST",
      json: payload,
      clientKey: input["idempotency_key"],
      // No transport retry: a timed-out decision may already have been recorded, and this layer
      // cannot tell. The `Idempotency-Key` header `call` sets is the other half — it is what
      // lets the API recognise a reviewer's resubmitted decision as the same one decision
      // instead of a second approval.
      idempotent: false,
    }),
    session.correlationId,
  );
});
