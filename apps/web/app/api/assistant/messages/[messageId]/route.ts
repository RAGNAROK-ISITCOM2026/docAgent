import { call } from "@/lib/bff/client";
import { badRequest, respond, withSessionAndParams } from "@/lib/bff/route";
import { RESOURCE_ID_PATTERN, type AssistantMessage } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * One message and, once answered, its reply. The API answers only the user who sent it, in the
 * tenant it was sent in; the id is checked against the contract's `ResourceId` before it is
 * interpolated into the upstream path.
 */
export const GET = withSessionAndParams<{ messageId: string }>(async (session, params) => {
  if (!RESOURCE_ID_PATTERN.test(params.messageId)) return badRequest(session.correlationId);
  return respond(
    await call<AssistantMessage>({ session, path: `/assistant/messages/${params.messageId}` }),
    session.correlationId,
  );
});
