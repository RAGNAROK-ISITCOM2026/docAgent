import { call, upload } from "@/lib/bff/client";
import { pickQuery } from "@/lib/bff/headers";
import { badRequest, refuse, respond, withSession } from "@/lib/bff/route";
import { defaultCorpusId, maxUploadBytes } from "@/lib/env";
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

  return respond(
    await upload<DocumentAccepted>({ session, path: "/documents", body: outgoing }),
    session.correlationId,
  );
});
