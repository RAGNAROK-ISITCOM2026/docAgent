import { openArtifact } from "@/lib/bff/client";
import { badRequest, isId, jsonError, refuse, withSessionAndParams } from "@/lib/bff/route";

export const dynamic = "force-dynamic";

const PDF = "application/pdf";

/**
 * Why an original cannot be viewed, as the upstream's `details.reason_code`. Only these four are
 * forwarded (as a top-level `reason_code`), because the viewer has a sentence for each; any
 * other reason stays behind and the viewer shows its generic note.
 */
const ORIGINAL_REASONS = [
  "original_not_pdf",
  "original_too_large",
  "original_not_available",
  "document_restricted",
] as const;

/**
 * Only `Sec-Fetch-Dest: empty` — a `fetch()` — is served. `document`, `iframe`, `embed` and
 * `object` are what a navigation, a frame or a plugin sends, and a crafted PDF opened that way on
 * our origin would run in the browser's own PDF viewer, outside every rule `OriginalViewer`
 * applies; any other destination (`image`, `script`, ...) is not the viewer either. A request
 * without the header (a browser too old to send it, a non-browser client) is still served: the
 * response is a sandboxed attachment either way.
 */
function isFetch(destination: string | null): boolean {
  return destination === null || destination === "empty";
}

/**
 * Streams the original uploaded PDF of one version to the in-app viewer
 * (`GET /documents/{document_id}/versions/{version_id}/original`, api-v1.yaml 1.8.0).
 *
 * The viewer reads it with `fetch()` and draws it with pdf.js, so the browser never needs to
 * render this response itself — and is told not to:
 *
 *  - **Fetch only.** A `Sec-Fetch-Dest` of `document`, `iframe`, `embed` or `object` is refused
 *    (403) before any upstream call.
 *  - **`attachment` with no filename, `Content-Security-Policy: sandbox; default-src 'none'`,
 *    `nosniff`.** If the URL is opened directly anyway, the file is a download, and a document
 *    rendered from it would have no origin, no script and no subresource. No filename, because a
 *    filename is document-derived.
 *  - **No buffer, no log.** The body is handed straight back; nothing here reads a byte or logs a
 *    header value. `no-store, private`: the same URL serves a different file per identity, and a
 *    frozen or erased document must stop being readable at once.
 *  - **The media type is this app's own.** Only `application/pdf` is accepted from upstream;
 *    anything else is cancelled and refused (415).
 *
 * The API refuses a frozen, erasure-blocked, quarantined or not-yet-accepted document and an
 * upload that is not a PDF. Those pass through the existing mapping (catalogue key, never
 * upstream text), plus an allowlisted `reason_code`, so the viewer can say which.
 */
export const GET = withSessionAndParams<{ documentId: string; versionId: string }>(
  async (session, params, request) => {
    if (!isFetch(request.headers.get("sec-fetch-dest"))) {
      return refuse("authorization_denied", 403, session.correlationId);
    }
    if (!isId(params.documentId) || !isId(params.versionId)) {
      return badRequest(session.correlationId);
    }

    const original = await openArtifact(
      session,
      `/documents/${params.documentId}/versions/${params.versionId}/original`,
      [PDF],
      request.signal,
    );
    if (!original.ok) {
      const reason = original.error.reasonCode;
      const known = (ORIGINAL_REASONS as readonly string[]).includes(reason ?? "");
      return jsonError(original.error, known && reason !== undefined ? { reason_code: reason } : undefined);
    }

    const essence = original.contentType?.split(";")[0]?.trim().toLowerCase() ?? "";
    if (essence !== PDF) {
      // Cancel rather than abandon, so the upstream connection is released now.
      await original.body.cancel().catch(() => undefined);
      return jsonError({
        code: "unsupported_media_type",
        messageKey: "error.unsupported_media_type",
        correlationId: session.correlationId,
        retryable: false,
        status: 415,
      });
    }

    return new Response(original.body, {
      status: 200,
      headers: {
        "Content-Type": PDF,
        "Content-Disposition": "attachment",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store, private",
        "X-Request-Id": session.correlationId,
      },
    });
  },
);
