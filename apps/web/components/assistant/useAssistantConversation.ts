"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { exportRequestBody, type ExportFormat } from "@/components/review/ExportForm";
import { useWriteKey } from "@/hooks/use-write-key";
import type { ExportTheme } from "@/lib/contracts";
import type { Locale } from "@/lib/i18n/config";
import {
  adoptConversation,
  chatRequestBody,
  rescope,
  parseAssistantMessage,
  pollUntilSettled,
  type ActionContext,
  type ConversationScope,
  type ParsedMessage,
  type PollOutcome,
} from "./chatProtocol";
import {
  NAV_HREF,
  analysisJobBody,
  cancelProposal,
  chooseExportRun,
  confirmProposal,
  idField,
  latestAgentRunId,
  proposeAction,
  refusalKey,
  settleProposal,
  updateAiEntry,
  updateExportChoice,
  type ActionResult,
  type ChatEntry,
  type GuidedAction,
} from "./guidedActions";
import type { HelpTopic } from "./helpTopics";

type Answer = { readonly ok: boolean; readonly body: unknown };
type Outcome =
  | { readonly ok: true; readonly result: ActionResult | null }
  | { readonly ok: false; readonly messageKey: string };

/**
 * Reads one BFF answer. A network failure answers `null` and the caller reports the action as
 * failed — closed, not open: nothing is assumed to have happened, and the retry reuses the same
 * idempotency key, so if the request did land it is not applied twice.
 */
async function settle(request: Promise<Response>): Promise<Answer | null> {
  try {
    const response = await request;
    return { ok: response.ok, body: await response.json().catch(() => null) };
  } catch {
    return null;
  }
}

function jsonPost(body: unknown): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

/** The catalogue key for a failed write: the BFF's own key (a 403 included), never its text. */
function refusalOf(answer: Answer | null): string {
  return answer === null ? "error.unexpected" : refusalKey(answer.body);
}

function refused(answer: Answer | null): Outcome {
  return { ok: false, messageKey: refusalOf(answer) };
}

/**
 * A document's recent jobs, through the same tenant-scoped route the reader uses. A read with no
 * side effect; `null` when it fails, which the callers treat as "no run" (closed: nothing is
 * proposed or opened on a guess).
 */
async function documentJobs(documentId: string): Promise<unknown> {
  const answer = await settle(
    fetch(`/api/jobs?document_id=${encodeURIComponent(documentId)}&limit=10`),
  );
  return answer?.ok ? answer.body : null;
}

/** Where an export proposal's run comes from: a run page, or a document page to resolve. */
export type ExportSource =
  | { readonly runId: string }
  | { readonly documentId: string; readonly documentRunParam: string | null };

/**
 * One idempotency key per logical write, from the existing `useWriteKey`. A logical write is
 * one conversation entry: a retry of the same entry keeps its key; a different entry rotates it.
 */
function useEntryKey(): readonly [(entryId: string) => string, () => void] {
  const [current, rotate] = useWriteKey();
  const owner = useRef<string | null>(null);
  const keyFor = useCallback(
    (entryId: string) => {
      if (owner.current !== entryId) {
        rotate();
        owner.current = entryId;
      }
      return current();
    },
    [current, rotate],
  );
  const done = useCallback(() => {
    rotate();
    owner.current = null;
  }, [rotate]);
  return [keyFor, done];
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/**
 * The conversation's state and the only code that sends anything.
 *
 * In the browser, chat history lives in React state only: this code never writes it to storage
 * and never logs it. What leaves the browser is each message the user sends (to
 * `POST /api/assistant/messages`, as `message`) and the writes of actions the user confirmed.
 * Server-side, the API stores chat messages for up to 7 days, within reach of access and erasure
 * requests; the in-chat notice (`agentDot.boundary`) and the privacy notice say so.
 */
export function useAssistantConversation(locale: Locale) {
  const router = useRouter();
  const [entries, setEntries] = useState<readonly ChatEntry[]>([]);
  const counter = useRef(0);
  // The conversation is scoped to the document page (see `rescope`); null until the first page.
  const scope = useRef<ConversationScope | null>(null);
  const mounted = useRef(true);
  const [jobKey, jobSent] = useEntryKey();
  const [exportKey, exportSent] = useEntryKey();
  const [chatKey, chatSent] = useEntryKey();

  // Polling stops when the panel's owner unmounts; a late answer is then simply not rendered.
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const nextId = useCallback(() => `agent-entry-${(counter.current += 1)}`, []);
  const append = useCallback(
    (entry: ChatEntry) => setEntries((current) => [...current, entry]),
    [],
  );

  const runExport = async (id: string, action: Extract<GuidedAction, { kind: "export" }>) => {
    // Exactly the run the confirm card named — never re-resolved here.
    const runId = action.runId;
    const body = exportRequestBody({
      runId,
      format: action.format,
      theme: action.theme,
      locale,
      idempotencyKey: exportKey(id),
    });
    const answer = await settle(fetch("/api/exports", jsonPost(body)));
    const jobId = answer?.ok ? idField(answer.body, "job_id") : null;
    if (jobId === null) return refused(answer);
    exportSent();
    const href = `/review/${encodeURIComponent(runId)}?export=${encodeURIComponent(jobId)}`;
    return { ok: true, result: { labelKey: "agentDot.export.follow", href } } as const;
  };

  const perform = async (id: string, action: GuidedAction): Promise<Outcome> => {
    switch (action.kind) {
      case "navigate":
        router.push(NAV_HREF[action.place]);
        return { ok: true, result: null };
      case "openRunReview": {
        const href = `/review/${encodeURIComponent(action.runId)}`;
        router.push(href);
        return { ok: true, result: { labelKey: "run.openReview", href } };
      }
      case "openEditor": {
        const href = `/editor/${encodeURIComponent(action.documentId)}`;
        router.push(href);
        return { ok: true, result: { labelKey: "editor.open", href } };
      }
      case "openReview": {
        const runId = latestAgentRunId(await documentJobs(action.documentId));
        if (runId === null) return { ok: false, messageKey: "agentDot.noRun" };
        const href = `/review/${encodeURIComponent(runId)}`;
        router.push(href);
        return { ok: true, result: { labelKey: "run.openReview", href } };
      }
      case "analyse": {
        const body = analysisJobBody(action.documentId, jobKey(id));
        const answer = await settle(fetch("/api/jobs", jsonPost(body)));
        const runId = answer?.ok ? idField(answer.body, "run_id") : null;
        if (runId === null) return refused(answer);
        jobSent();
        append({ id: nextId(), kind: "run", runId, documentId: action.documentId });
        return { ok: true, result: null };
      }
      case "export":
        return runExport(id, action);
    }
  };

  /** The confirm click. `confirmProposal` decides whether anything runs at all. */
  const confirm = (id: string) => {
    const gate = confirmProposal(entries, id);
    if (gate.action === null) return;
    setEntries(gate.entries);
    void perform(id, gate.action).then((outcome) =>
      setEntries((current) => settleProposal(current, id, outcome)),
    );
  };

  /**
   * Builds an export proposal with its run already resolved, so the confirm card can name it.
   * On a document page that means one read of the document's jobs *before* the card appears;
   * no write happens until the confirm click.
   */
  const prepareExport = async (source: ExportSource, choice: { format: ExportFormat; theme: ExportTheme }) => {
    const runId =
      "runId" in source
        ? source.runId
        : chooseExportRun(await documentJobs(source.documentId), source.documentRunParam);
    if (runId === null) {
      append({ id: nextId(), kind: "error", messageKey: "agentDot.noRun" });
      return;
    }
    const id = nextId();
    setEntries((current) => proposeAction(current, id, { kind: "export", runId, ...choice }));
  };

  const settleAi = (aiId: string, outcome: PollOutcome) => {
    if (outcome.kind === "cancelled") return;
    if (outcome.kind === "timeout") {
      setEntries((current) => updateAiEntry(current, aiId, { status: "timeout" }));
      return;
    }
    if (outcome.kind === "refused") {
      setEntries((current) =>
        updateAiEntry(current, aiId, { status: "refused", messageKey: outcome.messageKey }),
      );
      return;
    }
    showMessage(aiId, outcome.message);
  };

  const showMessage = (aiId: string, message: ParsedMessage) => {
    const reply = message.reply;
    if (message.state === "answered" && reply !== null) {
      setEntries((current) =>
        updateAiEntry(current, aiId, {
          status: "answered",
          text: reply.text,
          citations: reply.citations,
          modelId: reply.modelId,
        }),
      );
      // The reply's action is a proposal like any chip's: a card that waits for a confirm.
      if (reply.action !== null) {
        const id = nextId();
        const action = reply.action;
        setEntries((current) => proposeAction(current, id, action));
      }
      return;
    }
    // `answered` without a usable reply is reported as a failure, not as an empty bubble.
    const status = message.state === "unavailable" ? "unavailable" : "failed";
    setEntries((current) => updateAiEntry(current, aiId, { status, errorCode: message.errorCode }));
  };

  /**
   * The page changed (or a message is sent from it). A different document — or leaving a
   * document page, and coming back — starts a new conversation and draws a divider under the
   * earlier messages, which stay visible but are never sent again.
   */
  const enterPage = useCallback(
    (documentId: string | null) => {
      const next = rescope(scope.current, documentId);
      scope.current = next.scope;
      if (!next.changed) return;
      const id = nextId();
      setEntries((current) =>
        current.length === 0 || current[current.length - 1]?.kind === "divider"
          ? current
          : [...current, { id, kind: "divider" }],
      );
    },
    [nextId],
  );

  /**
   * Sends one typed message to the AI and follows it to a reply.
   *
   * `documentId` is the document page the message was typed on, captured by the caller in the
   * same event as the text; it is sent with this message only. The conversation id is kept for
   * current document page so the AI sees the thread, and dropped when the page changes.
   */
  const send = async (text: string, documentId: string | null, rights: ActionContext["can"]) => {
    enterPage(documentId);
    const sendScope = scope.current ?? { documentId, conversationId: null, epoch: 0 };
    const userId = nextId();
    const aiId = nextId();
    append({ id: userId, kind: "user", text });
    append({
      id: aiId,
      kind: "ai",
      status: "waiting",
      question: text,
      text: null,
      citations: [],
      modelId: null,
      errorCode: null,
      messageKey: null,
    });
    const body = chatRequestBody({
      text,
      conversationId: sendScope.conversationId,
      documentId,
      locale,
      idempotencyKey: chatKey(userId),
    });
    if (body === null) {
      setEntries((current) =>
        updateAiEntry(current, aiId, { status: "refused", messageKey: "agentDot.ai.tooLong" }),
      );
      return;
    }
    const context: ActionContext = { documentId, can: rights };
    const answer = await settle(fetch("/api/assistant/messages", jsonPost(body)));
    const queued = answer?.ok ? parseAssistantMessage(answer.body, context, locale) : null;
    if (queued === null) {
      settleAi(aiId, { kind: "refused", messageKey: refusalOf(answer) });
      return;
    }
    chatSent();
    // Adopted only if the page is still the one the message was sent from.
    if (scope.current !== null) {
      scope.current = adoptConversation(scope.current, sendScope.epoch, queued.conversationId);
    }
    if (queued.state !== "queued" && queued.state !== "running") {
      showMessage(aiId, queued);
      return;
    }
    const outcome = await pollUntilSettled({
      read: async () => {
        const read = await settle(
          fetch(`/api/assistant/messages/${encodeURIComponent(queued.messageId)}`),
        );
        if (read === null) return null;
        if (!read.ok) return { ok: false, messageKey: refusalKey(read.body) };
        const message = parseAssistantMessage(read.body, context, locale);
        return message === null ? { ok: false, messageKey: "error.unexpected" } : { ok: true, message };
      },
      sleep,
      now: () => Date.now(),
      cancelled: () => !mounted.current,
    });
    settleAi(aiId, outcome);
  };

  return {
    entries,
    enterPage,
    send: (text: string, documentId: string | null, rights: ActionContext["can"]) => void send(text, documentId, rights),
    prepareExport: (source: ExportSource, choice: { format: ExportFormat; theme: ExportTheme }) =>
      void prepareExport(source, choice),
    showTopic: (topic: HelpTopic) => append({ id: nextId(), kind: "guide", topic }),
    propose: (action: GuidedAction) => {
      // Minted outside the updater: React may call an updater twice, and an id must not move.
      const id = nextId();
      setEntries((current) => proposeAction(current, id, action));
    },
    confirm,
    cancel: (id: string) => setEntries((current) => cancelProposal(current, id)),
    chooseExport: (id: string, choice: Parameters<typeof updateExportChoice>[2]) =>
      setEntries((current) => updateExportChoice(current, id, choice)),
  };
}
