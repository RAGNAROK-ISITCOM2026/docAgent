import { call, upload } from "@/lib/bff/client";
import { pickQuery } from "@/lib/bff/headers";
import { badRequest, refuse, respond, withSession } from "@/lib/bff/route";
import { defaultCorpusId, defaultLegalBasisRef, maxUploadBytes } from "@/lib/env";
import {
  SENSITIVITY_VALUES,
  isOneOf,
  type DocumentAccepted,
  type DocumentPage,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

export const GET = withSession(async (session, request) => {
  const query = pickQuery(new URL(request.url).searchParams, [
    "corpus_id",
    "state",
    "limit",
    "cursor",
  ]);
  return respond(
    await call<DocumentPage>({ session, path: "/documents", query }),
    session.correlationId,
  );
});

/**
 * Creates the upload and returns as soon as the API has accepted it into quarantine. The scan,
 * the OCR and the Document IR are jobs; this handler waits for none of them.
 */
export const POST = withSession(async (session, request) => {
  const incoming = await request.formData();
  const file = incoming.get("file");
  if (!(file instanceof File) || file.size === 0) return badRequest(session.correlationId);
  // Refuse before the proxy does, so the user gets a reason instead of a reset connection.
  if (file.size > maxUploadBytes()) {
    return refuse("payload_too_large", 413, session.correlationId);
  }

  // Surface-supplied, one per pending submission (components/workspace/Uploader.tsx). It is the
  // only material this layer can key on: `lib/bff/client.ts` sets `Idempotency-Key` for a JSON
  // write by hashing the payload, and a multipart body has no canonical form it could hash
  // without buffering the file. Without it the API logged
  // `document.upload.not_idempotent reason_code=no_idempotency_key` on every deposit, so a
  // double-clicked submit was two documents.
  //
  // Not validated here beyond being a string: `writeIdempotencyKey` checks it against
  // CLIENT_KEY and falls back to hashing the payload when it does not match, so a malformed
  // value degrades to the previous behaviour instead of becoming a header the API must judge.
  const clientKey = incoming.get("idempotency_key");

  const sensitivity = incoming.get("sensitivity");
  // Unknown sensitivity is Sensitive, never a guess and never absent.
  const level = isOneOf(SENSITIVITY_VALUES, sensitivity) ? sensitivity : "sensitive";

  // The corpus is an authorization scope, so it is decided here and never read from the request.
  // A submitted `corpus_id` is ignored rather than validated: accepting one would let a client
  // choose which ACL scope its document lands in.
  const corpusId = defaultCorpusId();

  // The form is rebuilt field by field: forwarding the submitted FormData would relay any
  // extra part a client chose to add.
  const outgoing = new FormData();
  outgoing.set("file", file, "upload.bin"); // The filename is personal data and is not forwarded.
  outgoing.set("sensitivity", level);
  outgoing.set("corpus_id", corpusId);
  // Decided server-side for the same reason the corpus is. Omitted entirely when unconfigured,
  // which the API reads as `no_legal_basis` and answers with quarantine - the correct outcome
  // for a deployment that has recorded no basis, and never a guess.
  const basisRef = defaultLegalBasisRef();
  if (basisRef) outgoing.set("legal_basis_ref", basisRef);
  // `idempotency_key` is deliberately NOT a field of the rebuilt form, for the same reason
  // `app/api/jobs/route.ts` keeps it out of its JSON body: the API stores a hash of the body
  // beside the key, so a key that also sits in the body makes two identical submissions hash
  // differently - turning the safety mechanism into a second document or a 409.

  return respond(
    await upload<DocumentAccepted>({
      session,
      path: "/documents",
      body: outgoing,
      ...(typeof clientKey === "string" ? { clientKey } : {}),
      // `idempotent` stays at its default (false): the key makes the API deduplicate a repeated
      // submission, which is the defect being fixed, but it does not make this body safe for
      // `call` to replay on its own. Re-sending a consumed multipart stream is a separate
      // question from upstream deduplication, and it is not opened here.
    }),
    session.correlationId,
  );
});
