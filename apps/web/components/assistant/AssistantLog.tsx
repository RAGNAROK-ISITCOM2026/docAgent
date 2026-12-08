"use client";

import Link from "next/link";
import { ExportThemePicker } from "@/components/review/ExportThemePicker";
import { exportFormatsFor, type ExportFormat } from "@/components/review/ExportForm";
import { useRunStream } from "@/hooks/use-run-stream";
import { messageKeyFor } from "@/lib/bff/errors";
import type { ExportTheme } from "@/lib/contracts";
import type { Translate } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { AiAnswer } from "./AiAnswer";
import { actionLabelKey, shortRunId, type ActionOffer, type ChatEntry } from "./guidedActions";
import type { HelpTopic } from "./helpTopics";

/**
 * The conversation, rendered. Presentational: it holds no state and makes no request — every
 * button hands its intent back to `AgentDot`, which owns the confirm gate.
 *
 * Three voices, labelled so none passes for another: a **guide** reply is a curated catalogue
 * entry, deterministic and written by people; a **chat** reply is AI output and says it is not
 * reviewed; a **run** is a formal AI analysis that requires human review. What the user typed and
 * what the model wrote are rendered as text (React escapes it, `asDisplayText` already removed
 * bidi controls) and never become a link, an attribute or an action.
 */
export type LogHandlers = {
  readonly onConfirm: (id: string) => void;
  readonly onCancel: (id: string) => void;
  readonly onExportChoice: (
    id: string,
    choice: { readonly format?: ExportFormat; readonly theme?: ExportTheme },
  ) => void;
  readonly onPropose: (offer: ActionOffer) => void;
  /** Shows a guide topic locally: the fallback when the AI is unavailable. */
  readonly onTopic: (topic: HelpTopic) => void;
};

export type LogContext = {
  readonly t: Translate;
  readonly locale: Locale;
  /** The newest run entry. Only it holds a live stream; older ones link to their run page. */
  readonly liveRunEntryId: string | null;
  /** The related action offered under a topic's answer, if the user may take it here. */
  readonly topicAction: (topic: HelpTopic) => ActionOffer | null;
};

export function AssistantLog({
  entries,
  context,
  handlers,
}: {
  entries: readonly ChatEntry[];
  context: LogContext;
  handlers: LogHandlers;
}) {
  const { t } = context;
  return (
    <ol className="agent-dot__log" role="log" aria-live="polite" aria-label={t("agentDot.log")}>
      <li className="agent-msg agent-msg--guide">
        <span className="agent-msg__label">{t("agentDot.label.guide")}</span>
        <p>{t("agentDot.intro")}</p>
      </li>
      {entries.map((entry) =>
        entry.kind === "divider" ? (
          // Earlier messages stay readable above the line; none of them is sent again.
          <li key={entry.id} className="agent-divider" role="separator" aria-label={t("agentDot.newConversation")}>
            <span>{t("agentDot.newConversation")}</span>
          </li>
        ) : (
          <li key={entry.id} className={`agent-msg agent-msg--${voiceOf(entry)} motion-fade`}>
            <EntryView entry={entry} context={context} handlers={handlers} />
          </li>
        ),
      )}
    </ol>
  );
}

function voiceOf(entry: ChatEntry): string {
  if (entry.kind === "user") return "user";
  if (entry.kind === "run") return "ai";
  if (entry.kind === "ai") return entry.status === "answered" ? "chat" : "chat-pending";
  if (entry.kind === "error") return "error";
  if (entry.kind === "proposal") return "action";
  return "guide";
}

function EntryView({
  entry,
  context,
  handlers,
}: {
  entry: ChatEntry;
  context: LogContext;
  handlers: LogHandlers;
}) {
  const { t } = context;
  switch (entry.kind) {
    case "user":
      return (
        <>
          <span className="agent-msg__label">{t("agentDot.label.you")}</span>
          {/* The user's own words, as text. `bdi` so Latin typed in an Arabic UI keeps order. */}
          <p className="agent-msg__typed">
            <bdi>{entry.text}</bdi>
          </p>
        </>
      );
    case "guide":
      return <TopicAnswer topic={entry.topic} context={context} handlers={handlers} />;
    case "ai":
      return <AiAnswer entry={entry} context={context} handlers={handlers} />;
    case "proposal":
      return <ProposalCard entry={entry} context={context} handlers={handlers} />;
    case "run":
      return entry.id === context.liveRunEntryId ? (
        <LiveRun runId={entry.runId} documentId={entry.documentId} t={t} />
      ) : (
        <>
          <span className="agent-msg__label">{t("agentDot.label.ai")}</span>
          <Link className="dga-button dga-button--ghost dga-button--sm" href={`/runs/${entry.runId}`}>
            {t("run.title")}
          </Link>
        </>
      );
    case "error":
      return (
        <p role="alert" className="dga-error-text">
          {t(entry.messageKey)}
        </p>
      );
    case "divider":
      // Drawn by AssistantLog itself as a separator, never as a message bubble.
      return null;
  }
}

function TopicAnswer({
  topic,
  context,
  handlers,
}: {
  topic: HelpTopic;
  context: LogContext;
  handlers: LogHandlers;
}) {
  const { t } = context;
  const related = context.topicAction(topic);
  return (
    <>
      <span className="agent-msg__label">{t("agentDot.label.guide")}</span>
      <p className="agent-msg__title">{t(`agentDot.topic.${topic}.title`)}</p>
      <p>{t(`agentDot.topic.${topic}.answer`)}</p>
      {related === null ? null : (
        <button
          type="button"
          className="dga-button dga-button--sm press"
          onClick={() => handlers.onPropose(related)}
        >
          {t(actionLabelKey(related))}
        </button>
      )}
    </>
  );
}

/**
 * A guided action waiting for the user. Nothing has happened yet, and the card says so: the
 * action runs only from the confirm button, and only once (`confirmProposal`).
 */
export function ProposalCard({
  entry,
  context,
  handlers,
}: {
  entry: Extract<ChatEntry, { kind: "proposal" }>;
  context: LogContext;
  handlers: LogHandlers;
}) {
  const { t, locale } = context;
  const { action, status } = entry;
  // A failed attempt may be confirmed again: it keeps its id, and so its idempotency key, so a
  // retry after a lost answer cannot start the work twice.
  const open = status === "pending" || status === "failed";
  const titleId = `${entry.id}-title`;

  return (
    <div className="agent-proposal" role="group" aria-labelledby={titleId}>
      <span className="agent-msg__label">{t("agentDot.label.action")}</span>
      <p className="agent-msg__title" id={titleId}>
        {t(actionLabelKey(action))}
      </p>
      <p className="dga-help">{t(`agentDot.confirm.${action.kind}`)}</p>

      {/* The run this card acts on, known before the card appeared (resolved by the chat, or
          named by the AI's reply). The confirm uses exactly this id; the full id is in the title
          for anyone who needs to compare it. */}
      {action.kind === "export" || action.kind === "openRunReview" ? (
        <p className="agent-proposal__run">
          {t(action.kind === "export" ? "agentDot.export.run" : "agentDot.review.run")}{" "}
          <code title={action.runId}>
            <bdi>{shortRunId(action.runId)}</bdi>
          </code>
        </p>
      ) : null}

      {action.kind === "export" && status === "pending" ? (
        <div className="agent-proposal__choices">
          <label className="dga-field-label" htmlFor={`${entry.id}-format`}>
            {t("review.export.format")}
          </label>
          <select
            id={`${entry.id}-format`}
            className="dga-control"
            value={action.format}
            onChange={(event) =>
              handlers.onExportChoice(entry.id, {
                format: event.currentTarget.value as ExportFormat,
              })
            }
          >
            {exportFormatsFor(locale).map(({ value, disabled }) => (
              <option key={value} value={value} disabled={disabled}>
                {t(`review.export.format.${value}`)}
              </option>
            ))}
          </select>
          {action.format === "pdf" ? (
            <ExportThemePicker
              value={action.theme}
              onChange={(theme) => handlers.onExportChoice(entry.id, { theme })}
              t={t}
              compact
            />
          ) : null}
        </div>
      ) : null}

      {open ? (
        <div className="agent-proposal__buttons">
          <button
            type="button"
            className="dga-button dga-button--primary dga-button--sm press"
            onClick={() => handlers.onConfirm(entry.id)}
          >
            {status === "failed" ? t("agentDot.retry") : t("agentDot.confirm")}
          </button>
          {status === "pending" ? (
            <button
              type="button"
              className="dga-button dga-button--ghost dga-button--sm press"
              onClick={() => handlers.onCancel(entry.id)}
            >
              {t("agentDot.cancel")}
            </button>
          ) : null}
        </div>
      ) : null}

      <ProposalOutcome entry={entry} t={t} />
    </div>
  );
}

function ProposalOutcome({
  entry,
  t,
}: {
  entry: Extract<ChatEntry, { kind: "proposal" }>;
  t: Translate;
}) {
  if (entry.status === "running") {
    return (
      <p className="agent-proposal__state" role="status">
        <span className="agent-dot__pulse motion-live" aria-hidden="true" />
        {t("agentDot.working")}
      </p>
    );
  }
  if (entry.status === "cancelled") {
    return <p className="agent-proposal__state muted">{t("agentDot.cancelled")}</p>;
  }
  if (entry.status === "failed") {
    return (
      <p role="alert" className="dga-error-text">
        {t(entry.messageKey ?? "error.unexpected")}
      </p>
    );
  }
  if (entry.status === "done") {
    return entry.result === null ? (
      <p className="agent-proposal__state">{t("agentDot.done")}</p>
    ) : (
      <Link className="dga-button dga-button--sm press" href={entry.result.href}>
        {t(entry.result.labelKey)}
      </Link>
    );
  }
  return null;
}

/**
 * A run started from the chat, followed on the same AG-UI stream the run page uses. It ends
 * on the next step the user can take — the review when the answer waits for a human, the
 * document when the run is complete — and never on the answer itself: the report is withheld
 * until a reviewer approves it, and that is the point.
 */
function LiveRun({ runId, documentId, t }: { runId: string; documentId: string; t: Translate }) {
  const { view, status } = useRunStream(runId);
  const state =
    view.terminal === "run_completed"
      ? "completed"
      : view.terminal === "run_cancelled"
        ? "cancelled"
        : view.approvalRequired
          ? "awaiting_review"
          : view.runState;
  const done = view.steps.filter((step) => step.state === "finished").length;
  const total = view.steps.length;

  return (
    <div className="agent-run">
      <span className="agent-msg__label agent-msg__label--ai">{t("agentDot.label.ai")}</span>
      {state === "awaiting_review" ? (
        <>
          <p>{t("agentDot.run.awaitingReview")}</p>
          <Link className="dga-button dga-button--primary dga-button--sm press" href={`/review/${runId}`}>
            {t("run.openReview")}
          </Link>
        </>
      ) : state === "completed" ? (
        <>
          <p>{t("agentDot.run.completed")}</p>
          <Link
            className="dga-button dga-button--primary dga-button--sm press"
            href={`/workspace/${encodeURIComponent(documentId)}?run=${encodeURIComponent(runId)}`}
          >
            {t("agentDot.run.openDocument")}
          </Link>
        </>
      ) : state === "failed" || state === "cancelled" ? (
        <p role="alert" className="dga-error-text">
          {t(`run.state.${state}`)}
          {view.errorCode ? ` — ${t(messageKeyFor(view.errorCode))}` : null}
        </p>
      ) : (
        <>
          <p className="agent-run__line" role="status">
            <span className="agent-dot__pulse motion-live" aria-hidden="true" />
            {state === null ? t("agentDot.run.started") : t(`run.state.${state}`)}
            {total > 0 ? ` · ${t("agentDot.run.steps", { done, total })}` : null}
          </p>
          <span className="agent-run__track" aria-hidden="true">
            <span
              className="agent-run__fill"
              style={{ inlineSize: `${total === 0 ? 8 : Math.max(8, (done / total) * 100)}%` }}
            />
          </span>
          <span className={`dga-chip agent-run__stream stream-${status}`}>{t(`run.stream.${status}`)}</span>
        </>
      )}
      {view.gapDetected ? <p className="muted">{t("run.stream.gap")}</p> : null}
    </div>
  );
}
