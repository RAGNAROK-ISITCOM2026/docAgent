"use client";

import { CitationLink } from "@/components/ui";
import { messageKeyFor } from "@/lib/bff/errors";
import type { LogContext, LogHandlers } from "./AssistantLog";
import { formatReply } from "./chatProtocol";
import type { ChatEntry } from "./guidedActions";
import { HELP_TOPICS, matchHelpTopic } from "./helpTopics";

/**
 * One AI reply, from the typing indicator to its end. The indicator is a polite status, so a
 * screen reader hears "the assistant is writing" once rather than a stream of dots.
 */
export function AiAnswer({
  entry,
  context,
  handlers,
}: {
  entry: Extract<ChatEntry, { kind: "ai" }>;
  context: LogContext;
  handlers: LogHandlers;
}) {
  const { t } = context;
  const label = <span className="agent-msg__label agent-msg__label--chat">{t("agentDot.label.aiChat")}</span>;
  switch (entry.status) {
    case "waiting":
      return (
        <>
          {label}
          <p className="agent-typing" role="status">
            <span className="agent-typing__dots" aria-hidden="true">
              <span />
              <span />
              <span />
            </span>
            <span className="dga-visually-hidden">{t("agentDot.ai.typing")}</span>
          </p>
        </>
      );
    case "answered":
      return (
        <>
          {label}
          <ReplyText text={entry.text ?? ""} />
          {entry.citations.length > 0 ? (
            <span className="finding-cites agent-msg__cites">
              {entry.citations.map((citation, position) => (
                <CitationLink
                  key={`${citation.page_number}-${citation.block_id}-${position}`}
                  provenance={citation}
                  compact
                />
              ))}
            </span>
          ) : null}
          {entry.modelId === null ? null : (
            <span className="agent-msg__model">
              {t("agentDot.ai.model")} <bdi>{entry.modelId}</bdi>
            </span>
          )}
        </>
      );
    case "unavailable":
      return (
        <>
          {label}
          <p role="alert">
            {entry.errorCode === "provider_not_activated"
              ? t("agentDot.ai.notActivated")
              : t("agentDot.ai.unavailable")}
          </p>
          <GuideFallback question={entry.question} context={context} handlers={handlers} />
        </>
      );
    case "timeout":
      return (
        <>
          {label}
          <p role="alert" className="dga-error-text">
            {t("agentDot.ai.timeout")}
          </p>
        </>
      );
    case "failed":
    case "refused":
      return (
        <>
          {label}
          <p role="alert" className="dga-error-text">
            {entry.status === "refused"
              ? t(entry.messageKey ?? "error.unexpected")
              : `${t("agentDot.ai.failed")}${entry.errorCode ? ` ${t(messageKeyFor(entry.errorCode))}` : ""}`}
          </p>
        </>
      );
  }
}

/**
 * Model prose as plain text: paragraphs, line breaks and bullet lists, nothing else. Each piece
 * is a React text node inside the design system's isolating `bdi`, so no markup is produced and a
 * mixed-script passage cannot reorder the chrome around it.
 */
function ReplyText({ text }: { text: string }) {
  return (
    <div className="agent-reply">
      {formatReply(text).map((block, index) =>
        block.kind === "list" ? (
          <ul key={index}>
            {block.items.map((item, position) => (
              <li key={position}>
                <bdi className="dga-untrusted-text">{item}</bdi>
              </li>
            ))}
          </ul>
        ) : (
          <p key={index}>
            <bdi className="dga-untrusted-text">
              {block.lines.map((line, position) => (
                <span key={position}>
                  {position > 0 ? <br /> : null}
                  {line}
                </span>
              ))}
            </bdi>
          </p>
        ),
      )}
    </div>
  );
}

/**
 * What the chat offers when the AI cannot answer: the written guide, instantly. A topic matching
 * the question is shown first; every topic stays one click away.
 */
function GuideFallback({
  question,
  context,
  handlers,
}: {
  question: string;
  context: LogContext;
  handlers: LogHandlers;
}) {
  const { t, locale } = context;
  const matched = matchHelpTopic(question, locale);
  return (
    <div className="agent-fallback">
      <p className="agent-msg__title">{t("agentDot.ai.fallback")}</p>
      {matched === null ? null : (
        <>
          <p className="agent-msg__title">{t(`agentDot.topic.${matched}.title`)}</p>
          <p>{t(`agentDot.topic.${matched}.answer`)}</p>
        </>
      )}
      <ul className="agent-dot__chip-row">
        {HELP_TOPICS.map((topic) => (
          <li key={topic}>
            <button type="button" className="agent-chip press" onClick={() => handlers.onTopic(topic)}>
              {t(`agentDot.topic.${topic}.title`)}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
