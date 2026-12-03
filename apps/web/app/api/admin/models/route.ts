import { call } from "@/lib/bff/client";
import { respond, withSession } from "@/lib/bff/route";
import type { ModelEntry } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * The model registry, read-only.
 *
 * There is deliberately no role check here: the API requires `tenant_admin` plus
 * `PROVIDER_ADMIN` and answers 403 otherwise, and a second opinion in the BFF would be a second
 * place to get the authorization rule wrong. The surface hides the entry as an affordance; this
 * forwards, and the decision stays where it is owned.
 *
 * The registry carries no API key and cannot: `ModelEntry` is `additionalProperties: false` over
 * identifiers, capabilities, limits and governance metadata. A credential has no field to travel
 * in, which is what makes it safe to render this in a browser at all.
 */
export const GET = withSession(async (session) =>
  respond(await call<ModelEntry[]>({ session, path: "/admin/models" }), session.correlationId),
);
