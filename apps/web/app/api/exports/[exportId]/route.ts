import { openArtifact } from "@/lib/bff/client";
import { badRequest, isId, jsonError, withSessionAndParams } from "@/lib/bff/route";
import { EXPORT_MEDIA_TYPES } from "@/lib/contracts";

export const dynamic = "force-dynamic";

const ACCEPTED: readonly string[] = Object.values(EXPORT_MEDIA_TYPES);

/**
 * Picks the `Content-Type` this handler will send.
 *
 * The upstream value is *matched against* the allowlist, never forwarded. Echoing a
 * `Content-Type` chosen by something other than this app is how a stored file becomes stored
 * XSS: a CSV served as `text/html` executes in the reader's own origin. An unrecognised media
 * type therefore fails closed — the download is refused rather than served under a guess,
 * because a guess here is the browser deciding what to do with document bytes.
 */
function allowedMediaType(upstream: string | null): string | null {
  if (upstream === null) return null;
  // `application/json; charset=utf-8` must still match `application/json`.
  const essence = upstream.split(";")[0]?.trim().toLowerCase() ?? "";
  return ACCEPTED.find((candidate) => candidate === essence) ?? null;
}

/** A constant per media type. Never a filename from upstream, and never one from a document. */
const FILENAMES: Record<string, string> = {
  [EXPORT_MEDIA_TYPES.pdf]: "export.pdf",
  [EXPORT_MEDIA_TYPES.docx]: "export.docx",
  [EXPORT_MEDIA_TYPES.json]: "export.json",
  [EXPORT_MEDIA_TYPES.csv]: "export.csv",
};

/**
 * Streams a rendered export artefact to the reader.
 *
 * Three properties this handler owns, none of which the upstream can be trusted to provide:
 *
 *  - **It holds no buffer.** The body is handed straight back, so the web process never keeps a
 *    rendered PDF in memory and never becomes a place document content rests.
 *  - **The media type and the filename are this app's own**, from a four-entry allowlist keyed by
 *    the contract's `format` enum. The filename rule is the one the upload handler already
 *    follows in the other direction, for the same reason.
 *  - **`attachment` plus `nosniff`.** An artefact is document content and is never rendered in
 *    the app's origin; it is handed to the operating system as a file.
 *
 * The API re-checks the ACL at download time against the artefact's recorded sources rather than
 * inheriting it from export time, so a document frozen under art. 18 or erased after the render
 * makes this 403 or 404. The BFF does not cache and does not work around it: a 404 here means
 * "not available to you now", which is the only honest answer.
 */
export const GET = withSessionAndParams<{ exportId: string }>(async (session, params, request) => {
  if (!isId(params.exportId)) return badRequest(session.correlationId);

  const artifact = await openArtifact(
    session,
    `/exports/${params.exportId}`,
    ACCEPTED,
    request.signal,
  );
  if (!artifact.ok) return jsonError(artifact.error);

  const mediaType = allowedMediaType(artifact.contentType);
  if (mediaType === null) {
    // Cancel rather than abandon: an unread body on a dropped response holds the upstream
    // connection open for the lifetime of the request.
    await artifact.body.cancel().catch(() => undefined);
    return jsonError({
      code: "unsupported_media_type",
      messageKey: "error.unsupported_media_type",
      correlationId: session.correlationId,
      retryable: false,
      status: 415,
    });
  }

  return new Response(artifact.body, {
    status: 200,
    headers: {
      "Content-Type": mediaType,
      "Content-Disposition": `attachment; filename="${FILENAMES[mediaType] ?? "export.bin"}"`,
      "X-Content-Type-Options": "nosniff",
      // An export is a reviewed result for one reader; it is never a shared cache entry.
      "Cache-Control": "no-store, private",
      "X-Request-Id": session.correlationId,
    },
  });
});
