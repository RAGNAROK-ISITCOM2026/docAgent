"use client";

import { useCallback, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { exportRequestBody, type ExportFormat } from "@/components/review/ExportForm";
import { useWriteKey } from "@/hooks/use-write-key";
import type { ExportTheme } from "@/lib/contracts";
import type { Locale } from "@/lib/i18n/config";
import {
  NAV_HREF,
  analysisJobBody,
  canAskFromEntry,
  cancelProposal,
  chooseExportRun,
  confirmProposal,
  idField,
  latestAgentRunId,
  proposeAction,
  questionJobBody,
  refusalKey,
  settleProposal,
  updateExportChoice,
  type ActionResult,
  type ChatEntry,
  type GuidedAction,
} from "./guidedActions";
import { matchHelpTopic, type HelpTopic } from "./helpTopics";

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

/**
 * The conversation's state and the only code that sends anything.
 *
 * Chat history lives in React state and nowhere else: it is not stored, not logged, and not
 * sent. The single exception is the text of a document question, sent as `JobRequest.subject`
 * when — and only when — the user asks for that.
 */
export function useAssistantConversation(locale: Locale) {
  const router = useRouter();
  const [entries, setEntries] = useState<readonly ChatEntry[]>([]);
  const [askedIds, setAskedIds] = useState<ReadonlySet<string>>(() => new Set());
  const counter = useRef(0);
  const [jobKey, jobSent] = useEntryKey();
  const [exportKey, exportSent] = useEntryKey();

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

  const askDocument = async (entryId: string, question: string, documentId: string) => {
    if (askedIds.has(entryId)) return;
    const body = questionJobBody(question, documentId, jobKey(entryId));
    if (body === null) {
      append({ id: nextId(), kind: "error", messageKey: "assistant.compose.tooLong" });
      return;
    }
    setAskedIds((current) => new Set(current).add(entryId));
    const answer = await settle(fetch("/api/jobs", jsonPost(body)));
    const runId = answer?.ok ? idField(answer.body, "run_id") : null;
    if (runId === null) {
      // Unlocked again, so the same entry — and the same key — can be retried.
      setAskedIds((current) => {
        const next = new Set(current);
        next.delete(entryId);
        return next;
      });
      append({ id: nextId(), kind: "error", messageKey: refusalOf(answer) });
      return;
    }
    jobSent();
    append({ id: nextId(), kind: "run", runId, documentId });
  };

  /**
   * "Ask about this document" from an unanswered help entry. The document is the one recorded on
   * the entry when it was typed, and the request goes out only while that is still the open
   * page's document — text typed on document A is never sent as a question about document B.
   */
  const askFromEntry = (entryId: string, currentDocumentId: string | null, canRun: boolean) => {
    const entry = entries.find((candidate) => candidate.id === entryId);
    if (entry === undefined || entry.kind !== "unknown") return;
    if (!canAskFromEntry(entry, currentDocumentId, canRun) || entry.documentId === null) return;
    void askDocument(entry.id, entry.question, entry.documentId);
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

  /** A typed help message: answered from the catalogue, on the client, with no request. */
  const askHelp = (text: string, documentId: string | null) => {
    append({ id: nextId(), kind: "user", text });
    const topic = matchHelpTopic(text, locale);
    append(
      topic === null
        ? { id: nextId(), kind: "unknown", question: text, documentId }
        : { id: nextId(), kind: "guide", topic },
    );
  };

  /** A typed document question: shown, then sent as the subject of a new agent run. */
  const askAboutDocument = (text: string, documentId: string) => {
    const id = nextId();
    append({ id, kind: "user", text });
    void askDocument(id, text, documentId);
  };

  return {
    entries,
    askedIds,
    askHelp,
    askAboutDocument,
    askFromEntry,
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
