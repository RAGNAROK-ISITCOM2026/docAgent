import { afterEach, beforeEach, describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { POST as postMessage } from "../app/api/assistant/messages/route.ts";
import { GET as getMessage } from "../app/api/assistant/messages/[messageId]/route.ts";
import { AssistantLog } from "../components/assistant/AssistantLog.tsx";
import {
  POLL_BUDGET_MS,
  adoptConversation,
  chatRequestBody,
  rescope,
  formatReply,
  parseAssistantAction,
  parseAssistantMessage,
  pollDelayMs,
  pollUntilSettled,
  type ActionContext,
  type ConversationScope,
  type ParsedMessage,
} from "../components/assistant/chatProtocol.ts";
import { confirmProposal, proposeAction, type ChatEntry } from "../components/assistant/guidedActions.ts";
import { translator } from "../lib/i18n/client.ts";

/**
 * The conversational assistant (api-v1.yaml 1.7.0). Every typed message goes to the AI; the
 * guide is optional chips and the fallback when the AI is unavailable. A reply's text is model
 * output rendered as text, and its action is a proposal that runs only after a confirm.
 */

const read = (file: string): string => readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
const code = (file: string): string =>
  read(file)
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");

const DOC = "doc-0001";
const OTHER_DOC = "doc-0002";
const RUN = `run-${"a1b2c3d4".repeat(4)}`;
const MESSAGE = "msg-0001";
const CONVERSATION = "conv-0001";
const ALL: ActionContext["can"] = { run: true, export: true, admin: true };
const t = translator("en");

const message = (over: Record<string, unknown> = {}) => ({
  message_id: MESSAGE,
  conversation_id: CONVERSATION,
  state: "answered",
  created_at: "2026-12-08T10:00:00Z",
  reply: { text: "Hello", citations: [], model_id: "model-1", reviewed: false },
  error_code: null,
  ...over,
});

function aiEntry(over: Partial<Extract<ChatEntry, { kind: "ai" }>>): Extract<ChatEntry, { kind: "ai" }> {
  return {
    id: "a1",
    kind: "ai",
    status: "answered",
    question: "",
    text: null,
    citations: [],
    modelId: null,
    errorCode: null,
    messageKey: null,
    ...over,
  };
}

function render(entries: readonly ChatEntry[]): string {
  return renderToStaticMarkup(
    createElement(AssistantLog, {
      entries,
      context: { t, locale: "en", liveRunEntryId: null, topicAction: () => null },
      handlers: {
        onConfirm: () => {},
        onCancel: () => {},
        onExportChoice: () => {},
        onTopic: () => {},
        onPropose: () => {},
      },
    }),
  );
}

// ------------------------------------------------------------------ typed text goes to the AI

describe("typed text", () => {
  test("is sent to the AI, never matched against the guide", () => {
    const dot = code("components/assistant/AgentDot.tsx");
    expect(dot).toContain("chat.send(text, documentId, can)");
    expect(dot).not.toContain("askHelp");
    expect(dot).not.toContain("matchHelpTopic");
    const hook = code("components/assistant/useAssistantConversation.ts");
    expect(hook).toContain('fetch("/api/assistant/messages", jsonPost(body))');
    expect(hook).not.toContain("matchHelpTopic");
  });

  test("the request carries the user's words, the conversation, the locale and the key", () => {
    expect(
      chatRequestBody({
        text: "  What does clause 4 say?  ",
        conversationId: CONVERSATION,
        documentId: DOC,
        locale: "ar",
        idempotencyKey: "k-1",
      }),
    ).toEqual({
      message: "What does clause 4 say?",
      conversation_id: CONVERSATION,
      document_id: DOC,
      locale: "ar",
      idempotency_key: "k-1",
    });
  });

  test("document_id is sent only when the message was typed on a document page", () => {
    const body = chatRequestBody({
      text: "hello",
      conversationId: null,
      documentId: null,
      locale: "fr",
      idempotencyKey: "k",
    });
    expect(body).toEqual({ message: "hello", locale: "fr", idempotency_key: "k" });
    // And the page document is read in the submit event itself, from the same render as the text.
    expect(code("components/assistant/AgentDot.tsx")).toContain(
      "const { documentId, runId: pageRunId } = routeContext(pathname);",
    );
  });

  test("an empty, an over-long or a malformed-id message is not sent as such", () => {
    const base = { conversationId: null, documentId: null, locale: "en" as const, idempotencyKey: "k" };
    expect(chatRequestBody({ ...base, text: "   " })).toBeNull();
    expect(chatRequestBody({ ...base, text: "x".repeat(2001) })).toBeNull();
    expect(chatRequestBody({ ...base, text: "x".repeat(2000) })?.message.length).toBe(2000);
    const odd = chatRequestBody({ ...base, text: "hi", documentId: "doc/../x", conversationId: "a.b" });
    expect(odd).toEqual({ message: "hi", locale: "en", idempotency_key: "k" });
  });
});

// ------------------------------------------------------------------ one conversation per document

describe("conversation scope", () => {
  const bodyFor = (scope: ConversationScope) =>
    chatRequestBody({
      text: "hello",
      conversationId: scope.conversationId,
      documentId: scope.documentId,
      locale: "en",
      idempotencyKey: "k",
    });

  test("two documents never share a conversation_id", () => {
    let scope = rescope(null, DOC).scope;
    const sentOnA = scope.epoch;
    scope = adoptConversation(scope, sentOnA, "conv-a");
    expect(bodyFor(scope)?.conversation_id).toBe("conv-a");

    // Document B: a new conversation, and a late answer from A cannot plant A's id here.
    const moved = rescope(scope, OTHER_DOC);
    expect(moved.changed).toBe(true);
    scope = adoptConversation(moved.scope, sentOnA, "conv-a");
    expect(bodyFor(scope)?.conversation_id).toBeUndefined();
    expect(bodyFor(scope)?.document_id).toBe(OTHER_DOC);
    scope = adoptConversation(scope, scope.epoch, "conv-b");
    expect(bodyFor(scope)?.conversation_id).toBe("conv-b");

    // Back to A: not A's old conversation either — a fresh one.
    scope = rescope(scope, DOC).scope;
    expect(bodyFor(scope)?.conversation_id).toBeUndefined();
  });

  test("leaving a document page and coming back starts a new conversation", () => {
    let scope = adoptConversation(rescope(null, DOC).scope, 0, "conv-a");
    const off = rescope(scope, null);
    expect(off.changed).toBe(true);
    expect(off.scope.conversationId).toBeNull();
    scope = adoptConversation(off.scope, off.scope.epoch, "conv-none");
    const back = rescope(scope, DOC);
    expect(back.changed).toBe(true);
    expect(back.scope.conversationId).toBeNull();
  });

  test("staying on the same page keeps the conversation", () => {
    const scope = adoptConversation(rescope(null, DOC).scope, 0, "conv-a");
    const same = rescope(scope, DOC);
    expect(same.changed).toBe(false);
    expect(same.scope.conversationId).toBe("conv-a");
  });

  test("the chat rescopes on every page change and sends only the scope's conversation", () => {
    const dot = code("components/assistant/AgentDot.tsx");
    expect(dot).toContain("enterPage(documentId);");
    const hook = code("components/assistant/useAssistantConversation.ts");
    expect(hook).toContain("conversationId: sendScope.conversationId,");
    expect(hook).toContain("adoptConversation(scope.current, sendScope.epoch, queued.conversationId)");
  });

  test("the divider keeps earlier messages on screen and says why", () => {
    const html = render([
      { id: "u1", kind: "user", text: "about A" },
      { id: "d1", kind: "divider" },
      { id: "u2", kind: "user", text: "about B" },
    ]);
    expect(html).toContain("about A");
    expect(html).toContain('role="separator"');
    expect(html).toContain(t("agentDot.newConversation"));
  });
});

// ------------------------------------------------------------------ polling

function clock() {
  let now = 0;
  return {
    now: () => now,
    sleep: async (ms: number) => {
      now += ms;
    },
  };
}

const parsed = (state: ParsedMessage["state"]): ParsedMessage => ({
  messageId: MESSAGE,
  conversationId: CONVERSATION,
  state,
  reply: null,
  errorCode: null,
});

describe("polling", () => {
  test("stops on each terminal state", async () => {
    for (const terminal of ["answered", "failed", "unavailable"] as const) {
      const states = ["queued", "running", terminal];
      let reads = 0;
      const time = clock();
      const outcome = await pollUntilSettled({
        read: async () => ({ ok: true, message: parsed(states[reads++] as ParsedMessage["state"]) }),
        ...time,
        cancelled: () => false,
      });
      expect(outcome.kind).toBe("settled");
      expect(reads).toBe(3);
      expect(outcome.kind === "settled" ? outcome.message.state : null).toBe(terminal);
    }
  });

  test("stops at the budget with a timeout and never sleeps past it", async () => {
    let reads = 0;
    const time = clock();
    const outcome = await pollUntilSettled({
      read: async () => {
        reads += 1;
        return { ok: true, message: parsed("running") };
      },
      ...time,
      cancelled: () => false,
    });
    expect(outcome).toEqual({ kind: "timeout" });
    expect(time.now()).toBeLessThanOrEqual(POLL_BUDGET_MS);
    expect(reads).toBeGreaterThan(5);
    expect(reads < 40).toBe(true);
  });

  test("a refused read stops; a network failure is retried; cancelling stops", async () => {
    const refused = await pollUntilSettled({
      read: async () => ({ ok: false, messageKey: "error.not_found" }),
      ...clock(),
      cancelled: () => false,
    });
    expect(refused).toEqual({ kind: "refused", messageKey: "error.not_found" });

    let reads = 0;
    const retried = await pollUntilSettled({
      read: async () => (reads++ < 2 ? null : { ok: true, message: parsed("answered") }),
      ...clock(),
      cancelled: () => false,
    });
    expect(retried.kind).toBe("settled");

    const cancelled = await pollUntilSettled({
      read: async () => ({ ok: true, message: parsed("running") }),
      ...clock(),
      cancelled: () => true,
    });
    expect(cancelled).toEqual({ kind: "cancelled" });
  });

  test("backs off from one second to a four-second ceiling", () => {
    expect([0, 1, 2, 3, 4, 10].map(pollDelayMs)).toEqual([1000, 1500, 2250, 3375, 4000, 4000]);
  });
});

// ------------------------------------------------------------------ rendering a reply

describe("a reply on screen", () => {
  test("model text is escaped, keeps paragraphs and bullets, and is labelled unreviewed", () => {
    const html = render([
      aiEntry({
        text: "<script>alert(1)</script>\n\n- first <b>item</b>\n- second\nafter",
        modelId: "model-1",
      }),
    ]);
    expect(html).not.toContain("<script");
    expect(html).not.toContain("<b>");
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(html).toContain("<ul><li>");
    expect(html).toContain(t("agentDot.label.aiChat"));
    expect(html).toContain("model-1");
  });

  test("bidi overrides in a reply are removed before it is kept", () => {
    const out = parseAssistantMessage(
      message({ reply: { text: "safe‮txt.exe", citations: [], model_id: "m", reviewed: false } }),
      { documentId: null, can: ALL },
      "en",
    );
    expect(out?.reply?.text).toBe("safetxt.exe");
  });

  test("formatting produces strings only: paragraphs and lists", () => {
    expect(formatReply("a\nb\n\n* c\n• d")).toEqual([
      { kind: "paragraph", lines: ["a", "b"] },
      { kind: "list", items: ["c", "d"] },
    ]);
  });

  test("while waiting, a polite status announces that a reply is being written", () => {
    const html = render([aiEntry({ status: "waiting" })]);
    expect(html).toContain('role="status"');
    expect(html).toContain(t("agentDot.ai.typing"));
  });

  test("unavailable because not activated says so, then offers the guide", () => {
    const html = render([
      aiEntry({ status: "unavailable", errorCode: "provider_not_activated", question: "how do I export to pdf" }),
    ]);
    expect(html).toContain(t("agentDot.ai.notActivated").replace("'", "&#x27;"));
    expect(html).toContain(t("agentDot.ai.fallback"));
    // The matching topic first, then every topic as a chip.
    expect(html).toContain(t("agentDot.topic.export.title"));
    expect(html).toContain(t("agentDot.topic.privacy.title"));
    expect(html.indexOf(t("agentDot.ai.fallback"))).toBeGreaterThan(html.indexOf("Admin"));
  });

  test("other unavailable codes and timeouts get their own messages", () => {
    expect(render([aiEntry({ status: "unavailable", errorCode: "provider_unavailable" })])).toContain(
      t("agentDot.ai.unavailable"),
    );
    expect(render([aiEntry({ status: "timeout" })])).toContain(t("agentDot.ai.timeout"));
  });
});

// ------------------------------------------------------------------ the reply's action

const context: ActionContext = { documentId: DOC, can: ALL };

describe("a reply's action", () => {
  test("becomes a proposal card and runs only through the confirm gate", () => {
    const out = parseAssistantMessage(
      message({
        reply: {
          text: "I can export it.",
          citations: [],
          model_id: "m",
          reviewed: false,
          action: { kind: "export", run_id: RUN, format: "docx", theme: "moderne" },
        },
      }),
      context,
      "en",
    );
    const action = out?.reply?.action;
    expect(action).toEqual({ kind: "export", runId: RUN, format: "docx", theme: "moderne" });
    const entries = proposeAction([], "p1", action!);
    expect(render(entries)).toContain(">Confirm<");
    // Rendering is inert; only confirmProposal hands it out, once.
    const first = confirmProposal(entries, "p1");
    expect(first.action).toEqual(action!);
    expect(confirmProposal(first.entries, "p1").action).toBeNull();
    // The hook shows a reply's action as a proposal and never performs it directly.
    const hook = code("components/assistant/useAssistantConversation.ts");
    const show = hook.slice(hook.indexOf("const showMessage"), hook.indexOf("const send = async"));
    expect(show).toContain("proposeAction(current, id, action)");
    expect(show).not.toContain("perform(");
  });

  test("an unknown kind, target or malformed id is dropped", () => {
    for (const raw of [
      { kind: "approve_review", run_id: RUN },
      { kind: "navigate", target: "settings" },
      { kind: "navigate" },
      { kind: "open_review", run_id: "run.1" },
      { kind: "export", run_id: "../x" },
      { kind: "export" },
      "export",
      null,
    ]) {
      expect(parseAssistantAction(raw, context, "en")).toBeNull();
    }
  });

  test("an invalid format or theme falls back to the defaults rather than being forwarded", () => {
    expect(parseAssistantAction({ kind: "export", run_id: RUN, format: "html", theme: "neon" }, context, "en")).toEqual({
      kind: "export",
      runId: RUN,
      format: "pdf",
      theme: "classique",
    });
  });

  test("an action the user's rights do not allow is dropped", () => {
    const none = { documentId: DOC, can: { run: false, export: false, admin: false } };
    expect(parseAssistantAction({ kind: "start_analysis" }, none, "en")).toBeNull();
    expect(parseAssistantAction({ kind: "export", run_id: RUN }, none, "en")).toBeNull();
    expect(parseAssistantAction({ kind: "navigate", target: "admin" }, none, "en")).toBeNull();
    expect(parseAssistantAction({ kind: "navigate", target: "privacy" }, none, "en")).toEqual({
      kind: "navigate",
      place: "privacy",
    });
  });

  test("an action can name only the document the message was typed on", () => {
    expect(parseAssistantAction({ kind: "start_analysis" }, context, "en")).toEqual({
      kind: "analyse",
      documentId: DOC,
    });
    expect(parseAssistantAction({ kind: "start_analysis", document_id: OTHER_DOC }, context, "en")).toBeNull();
    expect(parseAssistantAction({ kind: "open_review", document_id: OTHER_DOC }, context, "en")).toBeNull();
    expect(
      parseAssistantAction({ kind: "navigate", target: "editor", document_id: OTHER_DOC }, context, "en"),
    ).toBeNull();
    expect(parseAssistantAction({ kind: "navigate", target: "editor" }, context, "en")).toEqual({
      kind: "openEditor",
      documentId: DOC,
    });
    // Off any document page, document actions have nothing to name.
    const nowhere = { documentId: null, can: ALL };
    expect(parseAssistantAction({ kind: "start_analysis", document_id: DOC }, nowhere, "en")).toBeNull();
    expect(parseAssistantAction({ kind: "open_review", run_id: RUN }, nowhere, "en")).toEqual({
      kind: "openRunReview",
      runId: RUN,
    });
  });

  test("a non-contract message is not parsed at all", () => {
    for (const body of [null, "x", message({ state: "done" }), message({ message_id: "a b" })]) {
      expect(parseAssistantMessage(body, context, "en")).toBeNull();
    }
    // A reply is read only from an answered message.
    expect(parseAssistantMessage(message({ state: "running" }), context, "en")?.reply).toBeNull();
  });
});

// ------------------------------------------------------------------ catalogues

test("every new chat key exists in fr, ar and en", () => {
  const keys = [
    "agentDot.label.aiChat",
    "agentDot.ai.typing",
    "agentDot.ai.model",
    "agentDot.ai.notActivated",
    "agentDot.ai.unavailable",
    "agentDot.ai.fallback",
    "agentDot.ai.timeout",
    "agentDot.ai.failed",
    "agentDot.ai.tooLong",
    "agentDot.boundary.document",
    "agentDot.review.run",
    "agentDot.action.openRunReview",
    "agentDot.action.openEditor",
    "agentDot.confirm.openRunReview",
    "agentDot.confirm.openEditor",
    "agentDot.newConversation",
  ];
  for (const locale of ["fr", "ar", "en"]) {
    const catalog = JSON.parse(read(`messages/${locale}.json`)) as Record<string, string>;
    for (const key of keys) expect(catalog[key]?.trim().length ?? 0).toBeGreaterThan(0);
    // The forced-choice copy is gone.
    expect("agentDot.unknown" in catalog).toBe(false);
  }
});

// ------------------------------------------------------------------ the BFF routes

const API = "http://api.internal:8000";
const realFetch = globalThis.fetch;
let calls: { url: string; init: RequestInit | undefined }[] = [];

function stubUpstream(status = 202, body: unknown = message({ state: "queued", reply: null })) {
  calls = [];
  globalThis.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    return Promise.resolve(
      new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }),
    );
  }) as typeof fetch;
}

const IDENTITY = {
  "x-forwarded-for": "203.0.113.7, 10.1.0.9",
  "remote-user": "u-0ab12cd3",
  "remote-groups": "reader",
  "x-request-id": "req-0001-abcd",
};

const post = (body: unknown) =>
  new Request("http://web.local/api/assistant/messages", {
    method: "POST",
    headers: { "content-type": "application/json", ...IDENTITY },
    body: JSON.stringify(body),
  });

describe("the BFF assistant routes", () => {
  beforeEach(() => {
    process.env["API_INTERNAL_URL"] = API;
    process.env["TRUSTED_PROXY_CIDRS"] = "10.1.0.0/16";
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  test("POST forwards exactly the contract fields, with the key as a header", async () => {
    stubUpstream();
    const response = await postMessage(
      post({
        message: "What is the notice period?",
        conversation_id: CONVERSATION,
        document_id: DOC,
        locale: "fr",
        idempotency_key: "k-1",
        tenant_id: "other-tenant",
        role: "tenant_admin",
      }),
    );
    expect(response.status).toBe(202);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.url).toBe(`${API}/api/v1/assistant/messages`);
    expect(JSON.parse(String(calls[0]?.init?.body))).toEqual({
      message: "What is the notice period?",
      conversation_id: CONVERSATION,
      document_id: DOC,
      locale: "fr",
    });
    expect(new Headers(calls[0]?.init?.headers as HeadersInit).get("idempotency-key") !== null).toBe(true);
  });

  test("POST refuses a malformed body before any upstream call", async () => {
    for (const body of [
      {},
      { message: "" },
      { message: "   " },
      { message: 42 },
      { message: "x".repeat(2001) },
      { message: "hi", conversation_id: "a.b" },
      { message: "hi", document_id: "../doc" },
      { message: "hi", locale: "de" },
    ]) {
      stubUpstream();
      const response = await postMessage(post(body));
      expect(response.status).toBe(400);
      expect(calls).toHaveLength(0);
    }
  });

  test("GET validates the message id against the contract and names only its path", async () => {
    stubUpstream(200, message());
    const ok = await getMessage(
      new Request(`http://web.local/api/assistant/messages/${MESSAGE}`, { headers: IDENTITY }),
      { params: Promise.resolve({ messageId: MESSAGE }) },
    );
    expect(ok.status).toBe(200);
    expect(calls[0]?.url).toBe(`${API}/api/v1/assistant/messages/${MESSAGE}`);

    for (const bad of ["a.b", "..", "a b", "x".repeat(65)]) {
      stubUpstream(200, message());
      const response = await getMessage(
        new Request("http://web.local/api/assistant/messages/x", { headers: IDENTITY }),
        { params: Promise.resolve({ messageId: bad }) },
      );
      expect(response.status).toBe(400);
      expect(calls).toHaveLength(0);
    }
  });
});
