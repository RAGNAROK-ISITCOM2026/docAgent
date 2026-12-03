import { call } from "@/lib/bff/client";
import { badRequest, isId, respond, withSessionAndParams } from "@/lib/bff/route";
import type { ExportManifest } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * The export manifest: what was exported, from which document versions, and the hash of the
 * exact bytes that were produced.
 *
 * Forwarded as-is rather than reshaped. It carries no URL and no token by design — the contract
 * is explicit that a manifest is a record, not a capability — so nothing in it becomes a
 * credential once it is in a browser. `artifact_ref` is an object-storage key and the surface
 * deliberately does not render it: it is an internal location, not something a reader can act on.
 *
 * `export_id` is the id of the job `POST /exports` returned, so it is an opaque prefixed id and
 * `isId` is the right check — not a uuid test (ADR 0019).
 */
export const GET = withSessionAndParams<{ exportId: string }>(async (session, params) => {
  if (!isId(params.exportId)) return badRequest(session.correlationId);

  return respond(
    await call<ExportManifest>({ session, path: `/exports/${params.exportId}/manifest` }),
    session.correlationId,
  );
});
