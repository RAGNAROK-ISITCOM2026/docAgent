import { call } from "@/lib/bff/client";
import { pickQuery } from "@/lib/bff/headers";
import { badRequest, respond, withSession } from "@/lib/bff/route";
import { defaultCorpusId } from "@/lib/env";
import {
  JOB_REQUEST_KIND_VALUES,
  isOneOf,
  type Job,
  type JobPage,
  type JobRequest,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

const ID = /^[A-Za-z0-9_.:-]{1,64}$/;

export const GET = withSession(async (session, request) => {
  const params = new URL(request.url).searchParams;
  const query = pickQuery(params, ["limit", "cursor"]);
  // `document_id` narrows inside the tenant clause upstream (api-v1.yaml `GET /jobs`). Forwarded
  // only when it is a well-formed id; a malformed one is dropped, not relayed.
  const documentId = params.get("document_id");
  if (documentId !== null && ID.test(documentId)) query.set("document_id", documentId);
  return respond(await call<JobPage>({ session, path: "/jobs", query }), session.correlationId);
});

/**
 * Creates a durable job and returns. This is the whole of the BFF's involvement in heavy work:
 * FastAPI enqueues on RabbitMQ, a worker executes, and progress comes back over the AG-UI
 * stream. Nothing here runs OCR, a RAG batch or a generation.
 */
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
  // The REQUEST vocabulary, not `Job.kind`. Validating against the wide one relayed
  // `kind: "ocr"` to an API that refuses it in validation, so the user saw a generic
  // 422 for a route that was never going to accept it.
  if (!isOneOf(JOB_REQUEST_KIND_VALUES, kind)) return badRequest(session.correlationId);

  const documentId = input["document_id"];
  // Decided server-side, like the upload's. A client-chosen corpus is a client-chosen ACL scope;
  // the API re-checks it regardless, but the UI never offers one and neither does this handler.
  const corpusId = defaultCorpusId();
  const subject = input["subject"];

  // `subject` is the user's own question: personal data, forwarded and never logged. It is
  // taken from the request body only — a subject composed from retrieved document text would
  // let a document write its own instruction.
  //
  // `idempotency_key` is deliberately NOT forwarded in the body. The API deduplicates on the
  // `Idempotency-Key` HEADER and stores a hash of the body beside it, so a key that also sits
  // in the body makes two identical submissions hash differently — turning the safety
  // mechanism into either a second job or a 409. It travels as `clientKey` instead.
  const payload = {
    kind,
    ...(typeof documentId === "string" && ID.test(documentId) ? { document_id: documentId } : {}),
    corpus_id: corpusId,
    ...(typeof subject === "string" && subject.length > 0 && subject.length <= 2000
      ? { subject }
      : {}),
  } as JobRequest;

  return respond(
    await call<Job>({
      session,
      path: "/jobs",
      method: "POST",
      json: payload,
      clientKey: input["idempotency_key"],
      // Retry is safe: the client always carries a key the API deduplicates on, because
      // `call` derives one for every JSON write.
      idempotent: true,
    }),
    session.correlationId,
  );
});
