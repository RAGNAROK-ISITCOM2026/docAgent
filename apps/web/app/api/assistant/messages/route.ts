import { call } from "@/lib/bff/client";
import { badRequest, respond, withSession } from "@/lib/bff/route";
import {
  ASSISTANT_LOCALE_VALUES,
  ASSISTANT_MESSAGE_MAX,
  RESOURCE_ID_PATTERN,
  isOneOf,
  type AssistantMessage,
  type AssistantMessageRequest,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

/** An optional id field: absent is fine, present must be a contract `ResourceId`. */
function optionalId(value: unknown): { ok: true; id: string | undefined } | { ok: false } {
  if (value === undefined || value === null) return { ok: true, id: undefined };
  return typeof value === "string" && RESOURCE_ID_PATTERN.test(value)
    ? { ok: true, id: value }
    : { ok: false };
}

/**
 * Queues one assistant reply and returns at once (202). The model call happens in worker-agent
 * behind RabbitMQ; this handler never waits for it and never generates anything itself.
 *
 * `message` is the user's own words: personal data, forwarded and never logged. Only the four
 * contract fields are forwarded. A malformed `conversation_id`, `document_id` or `locale` is
 * refused rather than dropped — dropping `document_id` would silently turn a question about a
 * document into a question about nothing, and the reply would read as if it had looked.
 * `idempotency_key` travels as `clientKey`, never in the body (see `app/api/jobs/route.ts`).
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

  const message = input["message"];
  if (
    typeof message !== "string" ||
    message.trim().length === 0 ||
    message.length > ASSISTANT_MESSAGE_MAX
  ) {
    return badRequest(session.correlationId);
  }

  const conversation = optionalId(input["conversation_id"]);
  const document = optionalId(input["document_id"]);
  if (!conversation.ok || !document.ok) return badRequest(session.correlationId);

  const locale = input["locale"];
  if (locale !== undefined && !isOneOf(ASSISTANT_LOCALE_VALUES, locale)) {
    return badRequest(session.correlationId);
  }

  const payload: AssistantMessageRequest = {
    message,
    ...(conversation.id === undefined ? {} : { conversation_id: conversation.id }),
    ...(document.id === undefined ? {} : { document_id: document.id }),
    ...(locale === undefined ? {} : { locale }),
  };

  return respond(
    await call<AssistantMessage>({
      session,
      path: "/assistant/messages",
      method: "POST",
      json: payload,
      clientKey: input["idempotency_key"],
      // The API deduplicates on the key `call` always sets, so a bounded retry cannot queue a
      // second reply to the same message.
      idempotent: true,
    }),
    session.correlationId,
  );
});
