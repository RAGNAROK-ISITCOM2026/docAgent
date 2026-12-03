import { call } from "@/lib/bff/client";
import { badRequest, respond, withSessionAndParams } from "@/lib/bff/route";
import {
  CORPUS_ID_PATTERN,
  DOCUMENT_TYPE_PATTERN,
  type CorpusMapping,
  type CorpusMappingRequest,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * Maps a corpus to the document type whose legal basis governs it.
 *
 * `PUT`, so no `Idempotency-Key`: the caller names the resource and a repeat with the same type
 * changes nothing. It grants nothing either — a mapped corpus still uploads nothing until a legal
 * basis is registered for that type, is active, and covers the purpose. "Configured" and
 * "permitted" stay two separate facts and this route supplies only the first.
 *
 * `corpus_id` is checked against the API's own alphabet rather than the looser path-parameter
 * declaration in the OpenAPI document, so a value the API would refuse never leaves here.
 */
export const PUT = withSessionAndParams<{ corpusId: string }>(
  async (session, params, request) => {
    if (!CORPUS_ID_PATTERN.test(params.corpusId)) return badRequest(session.correlationId);

    let body: unknown;
    try {
      body = await request.json();
    } catch {
      return badRequest(session.correlationId);
    }
    if (typeof body !== "object" || body === null) return badRequest(session.correlationId);
    const input = body as Record<string, unknown>;

    // Rebuilt from an allowlist of exactly one field. `CorpusMappingRequest` is
    // `additionalProperties: false`, so forwarding the caller's object wholesale would be a 422
    // at best, and at worst a way to smuggle a field the contract has not published.
    const documentType = input["document_type"];
    if (typeof documentType !== "string" || !DOCUMENT_TYPE_PATTERN.test(documentType)) {
      return badRequest(session.correlationId);
    }

    const payload = { document_type: documentType } as CorpusMappingRequest;

    return respond(
      await call<CorpusMapping>({
        session,
        path: `/admin/corpora/${params.corpusId}`,
        method: "PUT",
        json: payload,
        // No transport retry. The write is idempotent in effect, but the API records the actor
        // who changed a corpus's governance, so a replay is a second line in that journal for
        // one human decision. The operator sees the failure and decides again.
        idempotent: false,
      }),
      session.correlationId,
    );
  },
);

/**
 * Withdraws a mapping. The row is kept and comes back `active: false`, because what a corpus
 * *was* configured as is what an auditor needs and a deleted row answers no questions. A corpus
 * that was never configured is a 404, not a silent success.
 */
export const DELETE = withSessionAndParams<{ corpusId: string }>(async (session, params) => {
  if (!CORPUS_ID_PATTERN.test(params.corpusId)) return badRequest(session.correlationId);

  return respond(
    await call<CorpusMapping>({
      session,
      path: `/admin/corpora/${params.corpusId}`,
      method: "DELETE",
      idempotent: false,
    }),
    session.correlationId,
  );
});
