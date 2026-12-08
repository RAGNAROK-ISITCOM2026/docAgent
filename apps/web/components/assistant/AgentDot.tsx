"use client";

import { useEffect, useId, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { MAX_SUBJECT } from "@/components/reader/blockScope";
import { defaultExportFormat } from "@/components/review/ExportForm";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { DEFAULT_EXPORT_THEME } from "@/lib/contracts";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { AssistantLog } from "./AssistantLog";
import { actionLabelKey, routeContext, type ActionOffer, type ChatEntry } from "./guidedActions";
import { HELP_TOPICS, type HelpTopic } from "./helpTopics";
import { useAssistantConversation, type ExportSource } from "./useAssistantConversation";

/** Affordance flags from `toViewer`. A hidden chip is a courtesy; the API re-decides. */
export type AgentDotCan = { readonly run: boolean; readonly export: boolean; readonly admin: boolean };

type Mode = "help" | "document";

/**
 * The floating assistant on every authenticated page: a round button at the end corner that
 * opens a chat panel. Logical positioning, so it sits bottom-right in French and English and
 * bottom-left in Arabic with no direction-specific rule.
 *
 * It answers platform questions from a curated catalogue (instant, client-side, no model), sends
 * a document question as a normal agent run when the user asks for that, and proposes a few
 * guided actions that run only after a confirm click — with the user's own permissions, through
 * the BFF routes the rest of the app already uses. It cannot approve or reject a review, write
 * an admin route, or change a provider; there is no action for any of those.
 *
 * The panel is a non-modal dialog: the page stays usable beside it. Opening moves focus to the
 * input, Escape closes it from anywhere inside, and closing returns focus to the button.
 */
export function AgentDot({ locale, can }: { locale: Locale; can: AgentDotCan }) {
  const t = translator(locale);
  const pathname = usePathname();
  const reducedMotion = useReducedMotion();
  const panelId = useId();
  const titleId = useId();
  const inputId = useId();
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [mode, setMode] = useState<Mode>("help");
  const buttonRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const chat = useAssistantConversation(locale);

  const { documentId, runId: pageRunId } = routeContext(pathname);
  const canAskDocument = documentId !== null && can.run;
  const documentMode = mode === "document" && canAskDocument;

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end", behavior: reducedMotion ? "auto" : "smooth" });
  }, [chat.entries.length, reducedMotion]);

  function close() {
    setOpen(false);
    buttonRef.current?.focus();
  }


  const latestChatRun = [...chat.entries].reverse().find(
    (entry): entry is Extract<ChatEntry, { kind: "run" }> => entry.kind === "run",
  );

  /** Export is offered where a run can be named: a run page, a document page, or a chat run. */
  function exportOffer(): ActionOffer | null {
    const nameable = pageRunId !== null || documentId !== null || latestChatRun !== undefined;
    return can.export && nameable ? { kind: "export" } : null;
  }

  /**
   * Where the export's run comes from, read at the click. A run page names its run; a document
   * page is resolved from the document's own job list (its `?run=` only if that list confirms
   * it); otherwise the run last started in this chat, which the user watched start.
   */
  function exportSource(): ExportSource | null {
    const context = routeContext(pathname, window.location.search);
    if (context.runId !== null) return { runId: context.runId };
    if (context.documentId !== null) {
      return { documentId: context.documentId, documentRunParam: context.documentRunParam };
    }
    return latestChatRun === undefined ? null : { runId: latestChatRun.runId };
  }

  function offer(action: ActionOffer) {
    if (action.kind !== "export") {
      chat.propose(action);
      return;
    }
    const source = exportSource();
    if (source === null) return;
    chat.prepareExport(source, { format: defaultExportFormat(locale), theme: DEFAULT_EXPORT_THEME });
  }

  function availableActions(): ActionOffer[] {
    const actions: ActionOffer[] = [];
    if (documentId !== null && can.run) actions.push({ kind: "analyse", documentId });
    if (documentId !== null) actions.push({ kind: "openReview", documentId });
    const exporting = exportOffer();
    if (exporting !== null) actions.push(exporting);
    actions.push({ kind: "navigate", place: "workspace" }, { kind: "navigate", place: "review" });
    actions.push({ kind: "navigate", place: "privacy" });
    if (can.admin) actions.push({ kind: "navigate", place: "admin" });
    return actions;
  }

  function topicAction(topic: HelpTopic): ActionOffer | null {
    switch (topic) {
      case "upload":
        return { kind: "navigate", place: "workspace" };
      case "ask":
        return documentId !== null && can.run
          ? { kind: "analyse", documentId }
          : { kind: "navigate", place: "workspace" };
      case "review":
        return documentId !== null
          ? { kind: "openReview", documentId }
          : { kind: "navigate", place: "review" };
      case "editor":
        return null;
      case "export":
        return exportOffer();
      case "privacy":
        return { kind: "navigate", place: "privacy" };
      case "admin":
        return can.admin ? { kind: "navigate", place: "admin" } : null;
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (text.length === 0) return;
    if (documentMode && documentId !== null) chat.askAboutDocument(text, documentId);
    // The document page it was typed on travels with an unanswered entry, so a later
    // "ask about this document" can only ever mean this document.
    else chat.askHelp(text, documentId);
    setDraft("");
  }

  return (
    <div className="agent-dot" data-open={open}>
      {open ? (
        <section
          id={panelId}
          className="agent-dot__panel motion-rise"
          role="dialog"
          aria-modal="false"
          aria-labelledby={titleId}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.stopPropagation();
              close();
            }
          }}
        >
          <header className="agent-dot__head">
            <span className="agent-dot__avatar" aria-hidden="true">
              <DotGlyph />
            </span>
            <span className="agent-dot__heading">
              <h2 id={titleId} className="agent-dot__title">
                {t("agentDot.title")}
              </h2>
              <span className="agent-dot__subtitle">{t("agentDot.subtitle")}</span>
            </span>
            <button
              type="button"
              className="agent-dot__close dga-button dga-button--ghost dga-button--sm"
              aria-label={t("agentDot.close")}
              onClick={close}
            >
              <svg viewBox="0 0 16 16" className="dga-icon" aria-hidden="true" focusable="false">
                <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
            </button>
          </header>

          <div className="agent-dot__body">
            <AssistantLog
              entries={chat.entries}
              context={{
                t,
                locale,
                currentDocumentId: documentId,
                canRun: can.run,
                askedIds: chat.askedIds,
                liveRunEntryId: latestChatRun?.id ?? null,
                topicAction,
              }}
              handlers={{
                onConfirm: chat.confirm,
                onCancel: chat.cancel,
                onExportChoice: chat.chooseExport,
                onAskDocument: (entryId) => chat.askFromEntry(entryId, documentId, can.run),
                onPropose: offer,
              }}
            />
            <div ref={endRef} />
          </div>

          <div className="agent-dot__chips">
            <p className="agent-dot__chips-label" id={`${panelId}-topics`}>
              {t("agentDot.topics")}
            </p>
            <ul className="agent-dot__chip-row" aria-labelledby={`${panelId}-topics`}>
              {HELP_TOPICS.map((topic) => (
                <li key={topic}>
                  <button type="button" className="agent-chip press" onClick={() => chat.showTopic(topic)}>
                    {t(`agentDot.topic.${topic}.title`)}
                  </button>
                </li>
              ))}
            </ul>
            <p className="agent-dot__chips-label" id={`${panelId}-actions`}>
              {t("agentDot.actions")}
            </p>
            <ul className="agent-dot__chip-row" aria-labelledby={`${panelId}-actions`}>
              {availableActions().map((action) => (
                <li key={actionLabelKey(action)}>
                  <button
                    type="button"
                    className="agent-chip agent-chip--action press"
                    onClick={() => offer(action)}
                  >
                    {t(actionLabelKey(action))}
                  </button>
                </li>
              ))}
            </ul>
          </div>

          <form className="agent-dot__form" onSubmit={submit}>
            {canAskDocument ? (
              <div className="agent-dot__modes" role="group" aria-label={t("agentDot.mode.label")}>
                {(["help", "document"] as const).map((value) => (
                  <button
                    key={value}
                    type="button"
                    className="agent-dot__mode"
                    aria-pressed={mode === value}
                    onClick={() => setMode(value)}
                  >
                    {t(`agentDot.mode.${value}`)}
                  </button>
                ))}
              </div>
            ) : null}
            <label className="dga-visually-hidden" htmlFor={inputId}>
              {documentMode ? t("agentDot.input.document") : t("agentDot.input.help")}
            </label>
            <div className="agent-dot__compose">
              <textarea
                id={inputId}
                ref={inputRef}
                className="dga-control agent-dot__input"
                rows={2}
                maxLength={MAX_SUBJECT}
                value={draft}
                placeholder={documentMode ? t("agentDot.input.document") : t("agentDot.input.help")}
                onChange={(event) => setDraft(event.currentTarget.value)}
                onKeyDown={(event) => {
                  // Enter sends, Shift+Enter breaks the line; an IME composition is never cut.
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }}
              />
              <button
                type="submit"
                className="dga-button dga-button--primary agent-dot__send press"
                disabled={draft.trim().length === 0}
                aria-label={documentMode ? t("agentDot.send.document") : t("agentDot.send")}
              >
                <svg viewBox="0 0 16 16" className="dga-icon agent-dot__send-icon" aria-hidden="true" focusable="false">
                  <path d="M2.5 8h10M8.5 4l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </button>
            </div>
            <p className="agent-dot__note">
              {documentMode ? t("agentDot.askDocument.help") : t("agentDot.boundary")}
            </p>
          </form>
        </section>
      ) : null}

      <button
        ref={buttonRef}
        type="button"
        className="agent-dot__button press"
        aria-label={open ? t("agentDot.close") : t("agentDot.open")}
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <DotGlyph />
      </button>
    </div>
  );
}

/** The assistant's mark: a speech bubble holding a margin note's three lines. */
function DotGlyph() {
  return (
    <svg viewBox="0 0 24 24" className="agent-dot__glyph" aria-hidden="true" focusable="false">
      <path
        d="M5 5.5h14a1.5 1.5 0 0 1 1.5 1.5v8a1.5 1.5 0 0 1-1.5 1.5h-7.5L7 20v-3.5H5A1.5 1.5 0 0 1 3.5 15V7A1.5 1.5 0 0 1 5 5.5z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinejoin="round"
      />
      <path d="M7.5 9.5h9M7.5 12.5h6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}
