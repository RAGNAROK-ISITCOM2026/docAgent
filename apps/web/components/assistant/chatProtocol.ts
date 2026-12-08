import { defaultExportFormat } from "@/components/review/ExportForm";
import {
  ASSISTANT_ACTION_KIND_VALUES,
  ASSISTANT_ACTION_TARGET_VALUES,
  ASSISTANT_MESSAGE_MAX,
  ASSISTANT_MESSAGE_STATE_VALUES,
  ASSISTANT_REPLY_MAX,
  DEFAULT_EXPORT_THEME,
  EXPORT_FORMAT_VALUES,
  EXPORT_THEME_VALUES,
  RESOURCE_ID_PATTERN,
  isOneOf,
  type AssistantMessageRequest,
  type AssistantMessageState,
  type Provenance,
} from "@/lib/contracts";
import type { Locale } from "@/lib/i18n/config";
import { asDisplayText } from "@/lib/sanitize";
import type { GuidedAction } from "./guidedActions";

/**
 * The conversational assistant's wire rules, as pure functions (api-v1.yaml 1.7.0,
 * `POST /assistant/messages`, `GET /assistant/messages/{message_id}`).
 *
 * Everything that arrives here is re-validated even though the BFF passed it through: the reply
 * is model output, so its text is untrusted, its citations are rendered only if citable, and its
 * `action` is a *proposal* that is checked against the contract enums, the contract id alphabet,
 * the user's affordance flags and the document the message was typed on — and dropped whole if
 * any of that fails. Nothing here sends, stores or logs anything.
 */

export type ChatRequestBody = AssistantMessageRequest & { readonly idempotency_key: string };

/**
 * The body of one chat message. `message` is the user's words exactly as typed (trimmed);
 * `document_id` is the document page the message was typed on — the caller passes it from the
 * same render that captured the text, so it can never be a page opened afterwards.
 */
export function chatRequestBody(input: {
  readonly text: string;
  readonly conversationId: string | null;
  readonly documentId: string | null;
  readonly locale: Locale;
  readonly idempotencyKey: string;
}): ChatRequestBody | null {
  const message = input.text.trim();
  if (message.length === 0 || message.length > ASSISTANT_MESSAGE_MAX) return null;
  const conversation =
    input.conversationId !== null && RESOURCE_ID_PATTERN.test(input.conversationId)
      ? { conversation_id: input.conversationId }
      : {};
  const document =
    input.documentId !== null && RESOURCE_ID_PATTERN.test(input.documentId)
      ? { document_id: input.documentId }
      : {};
  return {
    message,
    ...conversation,
    ...document,
    locale: input.locale,
    idempotency_key: input.idempotencyKey,
  };
}

/** What a proposed action may use: the user's affordance flags and the message's document. */
export type ActionContext = {
  readonly documentId: string | null;
  readonly can: { readonly run: boolean; readonly export: boolean; readonly admin: boolean };
};

function contractId(value: unknown): string | null {
  return typeof value === "string" && RESOURCE_ID_PATTERN.test(value) ? value : null;
}

/**
 * The document an action may name: only the one the message was typed on. An action naming any
 * other document is dropped, which keeps the cross-document guard of the typed-question path:
 * a reply to a question about A cannot propose work on B.
 */
function sameDocument(raw: unknown, context: ActionContext): string | null {
  if (context.documentId === null) return null;
  if (raw === undefined || raw === null) return context.documentId;
  return contractId(raw) === context.documentId ? context.documentId : null;
}

/**
 * Turns `reply.action` into one of the assistant's own guided actions, or `null`.
 *
 * Dropped (never shown, never executed): an unknown `kind` or `target`, a malformed id, a
 * document other than the message's, an export without a concrete `run_id` (the card must name
 * the run it will export), and any action the user's flags do not allow — `start_analysis`
 * without `can.run`, `export` without `can.export`, `navigate` to admin without `can.admin`.
 * The API re-decides every request regardless; this keeps an impossible button off the screen.
 */
export function parseAssistantAction(raw: unknown, context: ActionContext, locale: Locale): GuidedAction | null {
  if (typeof raw !== "object" || raw === null) return null;
  const action = raw as Record<string, unknown>;
  const kind = action["kind"];
  if (!isOneOf(ASSISTANT_ACTION_KIND_VALUES, kind)) return null;

  switch (kind) {
    case "start_analysis": {
      const documentId = sameDocument(action["document_id"], context);
      return context.can.run && documentId !== null ? { kind: "analyse", documentId } : null;
    }
    case "open_review": {
      const rawRun = action["run_id"];
      if (rawRun !== undefined && rawRun !== null) {
        // A run named but malformed drops the action, rather than falling back to another run.
        const runId = contractId(rawRun);
        return runId === null ? null : { kind: "openRunReview", runId };
      }
      const documentId = sameDocument(action["document_id"], context);
      return documentId === null ? null : { kind: "openReview", documentId };
    }
    case "export": {
      const runId = contractId(action["run_id"]);
      if (!context.can.export || runId === null) return null;
      const format = isOneOf(EXPORT_FORMAT_VALUES, action["format"])
        ? action["format"]
        : defaultExportFormat(locale);
      const theme = isOneOf(EXPORT_THEME_VALUES, action["theme"])
        ? action["theme"]
        : DEFAULT_EXPORT_THEME;
      return { kind: "export", runId, format, theme };
    }
    case "navigate":
      return navigation(action, context);
  }
}

function navigation(action: Record<string, unknown>, context: ActionContext): GuidedAction | null {
  const target = action["target"];
  if (!isOneOf(ASSISTANT_ACTION_TARGET_VALUES, target)) return null;
  if (target === "editor") {
    const documentId = sameDocument(action["document_id"], context);
    return documentId === null ? null : { kind: "openEditor", documentId };
  }
  if (target === "admin" && !context.can.admin) return null;
  return { kind: "navigate", place: target };
}

/** A reply, as the chat keeps it: sanitised text, citations, the model, and a checked action. */
export type ParsedReply = {
  readonly text: string;
  readonly citations: readonly Provenance[];
  readonly modelId: string | null;
  readonly action: GuidedAction | null;
};

export type ParsedMessage = {
  readonly messageId: string;
  readonly conversationId: string;
  readonly state: AssistantMessageState;
  readonly reply: ParsedReply | null;
  readonly errorCode: string | null;
};

const ERROR_CODE = /^[a-z_]{1,64}$/;

function parseReply(raw: unknown, context: ActionContext, locale: Locale): ParsedReply | null {
  if (typeof raw !== "object" || raw === null) return null;
  const reply = raw as Record<string, unknown>;
  const text = asDisplayText(reply["text"], ASSISTANT_REPLY_MAX);
  if (text.trim().length === 0) return null;
  const citations = Array.isArray(reply["citations"])
    ? (reply["citations"].filter((item) => typeof item === "object" && item !== null).slice(0, 20) as Provenance[])
    : [];
  return {
    text,
    citations,
    modelId: contractId(reply["model_id"]),
    action: parseAssistantAction(reply["action"], context, locale),
  };
}

/** An `AssistantMessage` from the BFF, or `null` when it is not contract-shaped. */
export function parseAssistantMessage(
  body: unknown,
  context: ActionContext,
  locale: Locale,
): ParsedMessage | null {
  if (typeof body !== "object" || body === null) return null;
  const message = body as Record<string, unknown>;
  const messageId = contractId(message["message_id"]);
  const conversationId = contractId(message["conversation_id"]);
  const state = message["state"];
  if (messageId === null || conversationId === null) return null;
  if (!isOneOf(ASSISTANT_MESSAGE_STATE_VALUES, state)) return null;
  const errorCode = message["error_code"];
  return {
    messageId,
    conversationId,
    state,
    reply: state === "answered" ? parseReply(message["reply"], context, locale) : null,
    errorCode: typeof errorCode === "string" && ERROR_CODE.test(errorCode) ? errorCode : null,
  };
}

export function isTerminal(state: AssistantMessageState): boolean {
  return state === "answered" || state === "failed" || state === "unavailable";
}

/** 1 s, then ×1.5 up to 4 s. A minute of waiting is about twenty requests. */
export function pollDelayMs(attempt: number): number {
  return Math.min(4000, Math.round(1000 * 1.5 ** Math.max(0, attempt)));
}

/** How long the chat waits for a reply before it says so and stops asking. */
export const POLL_BUDGET_MS = 60_000;

export type PollOutcome =
  | { readonly kind: "settled"; readonly message: ParsedMessage }
  | { readonly kind: "refused"; readonly messageKey: string }
  | { readonly kind: "timeout" }
  | { readonly kind: "cancelled" };

/**
 * One answer from `GET /api/assistant/messages/{id}`: the parsed message, a refusal key, or
 * `null` for a network failure (retried within the budget — failing open on the *wait*, never
 * on what is shown: nothing is rendered that did not arrive).
 */
export type PollRead = () => Promise<
  { readonly ok: true; readonly message: ParsedMessage } | { readonly ok: false; readonly messageKey: string } | null
>;

/**
 * Polls until the message is terminal, a read is refused, the budget runs out, or the caller
 * cancels (the panel unmounted). Dependencies are injected so the stopping rules are testable
 * without timers or a network.
 */
export async function pollUntilSettled(deps: {
  readonly read: PollRead;
  readonly sleep: (ms: number) => Promise<void>;
  readonly now: () => number;
  readonly cancelled: () => boolean;
  readonly budgetMs?: number;
}): Promise<PollOutcome> {
  const started = deps.now();
  const budget = deps.budgetMs ?? POLL_BUDGET_MS;
  for (let attempt = 0; ; attempt += 1) {
    const delay = pollDelayMs(attempt);
    if (deps.now() - started + delay > budget) return { kind: "timeout" };
    await deps.sleep(delay);
    if (deps.cancelled()) return { kind: "cancelled" };
    const answer = await deps.read();
    if (deps.cancelled()) return { kind: "cancelled" };
    if (answer === null) continue;
    if (!answer.ok) return { kind: "refused", messageKey: answer.messageKey };
    if (isTerminal(answer.message.state)) return { kind: "settled", message: answer.message };
  }
}

/** A block of reply text: a paragraph of lines, or a list of bullet items. */
export type ReplyBlock =
  | { readonly kind: "paragraph"; readonly lines: readonly string[] }
  | { readonly kind: "list"; readonly items: readonly string[] };

const BULLET = /^\s*(?:[-*•])\s+(.*)$/;

/**
 * Splits reply text into paragraphs (blank lines) and bullet lists (`- `, `* `, `• `). Plain
 * strings only — no markdown is interpreted, no markup is produced, and every piece is still
 * rendered by React as text.
 */
export function formatReply(text: string): readonly ReplyBlock[] {
  const blocks: ReplyBlock[] = [];
  for (const chunk of text.split(/\n\s*\n/)) {
    let lines: string[] = [];
    let items: string[] = [];
    const flushLines = () => {
      if (lines.length > 0) blocks.push({ kind: "paragraph", lines });
      lines = [];
    };
    const flushItems = () => {
      if (items.length > 0) blocks.push({ kind: "list", items });
      items = [];
    };
    for (const line of chunk.split("\n")) {
      const bullet = BULLET.exec(line);
      if (bullet) {
        flushLines();
        items.push(bullet[1]!.trim());
      } else if (line.trim().length > 0) {
        flushItems();
        lines.push(line.trim());
      }
    }
    flushLines();
    flushItems();
  }
  return blocks;
}

/**
 * A conversation belongs to one document page (or to "no document"). Moving to another document,
 * or off a document page and back, starts a new conversation: the next message goes without a
 * `conversation_id`, so the AI's thread can never carry one document's context into another —
 * fail closed. `epoch` counts those moves, so an answer that was in flight when the page changed
 * cannot plant the old conversation id in the new scope.
 */
export type ConversationScope = {
  readonly documentId: string | null;
  readonly conversationId: string | null;
  readonly epoch: number;
};

/** The scope for the page now open. `changed` is true when a new conversation starts. */
export function rescope(
  scope: ConversationScope | null,
  documentId: string | null,
): { readonly scope: ConversationScope; readonly changed: boolean } {
  if (scope === null) return { scope: { documentId, conversationId: null, epoch: 0 }, changed: false };
  if (scope.documentId === documentId) return { scope, changed: false };
  return { scope: { documentId, conversationId: null, epoch: scope.epoch + 1 }, changed: true };
}

/** Records the conversation id the API returned, only if the scope it was sent in still holds. */
export function adoptConversation(
  scope: ConversationScope,
  sentInEpoch: number,
  conversationId: string,
): ConversationScope {
  return scope.epoch === sentInEpoch ? { ...scope, conversationId } : scope;
}
