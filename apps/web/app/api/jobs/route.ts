import { call } from "@/lib/bff/client";
import { pickQuery } from "@/lib/bff/headers";
import { badRequest, respond, withSession } from "@/lib/bff/route";
import { defaultCorpusId } from "@/lib/env";
import {
  JOB_KIND_VALUES,
  isOneOf,
  type Job,
  type JobPage,
  type JobRequest,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

const ID = /^[A-Za-z0-9_.:-]{1,64}$/;
const IDEMPOTENCY_KEY = /^[A-Za-z0-9_-]{1,128}$/;

export const GET = withSession(async (session, request) => {
  const query = pickQuery(new URL(request.url).searchParams, ["limit", "cursor"]);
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
  if (!isOneOf(JOB_KIND_VALUES, kind)) return badRequest(session.correlationId);

  const documentId = input["document_id"];
  // Decided server-side, like the upload's. A client-chosen corpus is a client-chosen ACL scope;
  // the API re-checks it regardless, but the UI never offers one and neither does this handler.
  const corpusId = defaultCorpusId();
  const subject = input["subject"];
  const idempotencyKey = input["idempotency_key"];

  // `subject` is the user's own question: personal data, forwarded and never logged. It is
  // taken from the request body only — a subject composed from retrieved document text would
  // let a document write its own instruction.
  const payload = {
    kind,
    ...(typeof documentId === "string" && ID.test(documentId) ? { document_id: documentId } : {}),
    corpus_id: corpusId,
    ...(typeof subject === "string" && subject.length > 0 && subject.length <= 2000
      ? { subject }
      : {}),
    ...(typeof idempotencyKey === "string" && IDEMPOTENCY_KEY.test(idempotencyKey)
      ? { idempotency_key: idempotencyKey }
      : {}),
  } as JobRequest;

  return respond(
    await call<Job>({
      session,
      path: "/jobs",
      method: "POST",
      json: payload,
      // Retry is safe only because the caller supplied a key the API deduplicates on.
      idempotent: "idempotency_key" in payload,
    }),
    session.correlationId,
  );
});
