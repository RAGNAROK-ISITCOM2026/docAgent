"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import {
  MAX_SUBJECT,
  composeSubject,
  formatScopeRef,
  instructionLimit,
  selectBlockScope,
  useBlockScope,
} from "./blockScope";

/**
 * The reader's own question, sent as `JobRequest.subject` with an agent run.
 *
 * The contract is explicit that the subject must come from the user and is never logged, so
 * nothing here is prefilled from the document and no suggestion is derived from its content —
 * a question composed out of retrieved text would let a document write its own instruction.
 *
 * A scope does not change that. When the reader has selected a block, the subject becomes their
 * words plus the block's **locator** — `[scope: p.4 / b-12]` — and never a line of the block.
 * `composeSubject` is the only thing that builds the string, it takes no document text, and
 * `blockScope.ts` holds the reasoning. The worker resolves the locator against the Document IR,
 * behind the ACL, which is the only place the passage should be read.
 */
export function Composer({ documentId, locale }: { documentId: string; locale: Locale }) {
  const t = translator(locale);
  const router = useRouter();
  const [instruction, setInstruction] = useState("");
  const [pending, setPending] = useState(false);
  const [messageKey, setMessageKey] = useState<string | null>(null);
  const [writeKey, rotateWriteKey] = useWriteKey();
  const scope = useBlockScope(documentId);

  // The marker takes room inside the contract's 2000 characters, so the room left for the
  // reader's words shrinks when a block is scoped rather than the request failing later.
  const limit = instructionLimit(scope);
  const subject = composeSubject(instruction, scope);
  const tooLong = subject.length > MAX_SUBJECT;
  const empty = subject.length === 0;

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (tooLong || empty) return;
    setPending(true);
    setMessageKey(null);

    let response: Response;
    let body: unknown;
    try {
      response = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: "agent",
          document_id: documentId,
          subject,
          // Stable across every attempt at this one question, so a double submit asks once.
          idempotency_key: writeKey(),
        }),
      });
      body = await response.json().catch(() => null);
    } catch {
      setMessageKey("error.unexpected");
      setPending(false);
      return;
    }
    setPending(false);

    if (!response.ok) {
      setMessageKey(
        typeof body === "object" && body !== null && "message_key" in body
          ? String((body as { message_key: unknown }).message_key)
          : "error.unexpected",
      );
      return;
    }

    const runId =
      typeof body === "object" && body !== null && "run_id" in body
        ? (body as { run_id: unknown }).run_id
        : null;
    if (typeof runId !== "string") {
      setMessageKey("error.unexpected");
      return;
    }

    setInstruction("");
    // The scope belonged to the request that has just been made. Leaving it attached would
    // silently scope the next, different question to the same block.
    selectBlockScope(documentId, null);
    rotateWriteKey();
    // Back to the document with its run attached, so the agents' work appears
    // beside the document it was done on rather than on a separate page.
    router.push(`/workspace/${encodeURIComponent(documentId)}?run=${encodeURIComponent(runId)}`);
  }

  return (
    <form className="composer" onSubmit={submit}>
      {/* What the request will cover, stated before the reader types for it: either a locator
          they can remove, or a sentence saying the request covers the whole document. Never
          nothing — the scope changes what the agents are asked to do. */}
      {scope === null ? (
        <p className="dga-help scope-none">{t("reader.scope.none")}</p>
      ) : (
        <p className="scope-current">
          <span className="scope-current__ref">
            {t("reader.scope.current")}{" "}
            {/* The locator, isolated: a latin block id must not reorder the Arabic label. */}
            <bdi>{formatScopeRef(scope)}</bdi>
          </span>
          <button
            type="button"
            className="dga-button dga-button--ghost press"
            onClick={() => selectBlockScope(documentId, null)}
          >
            {t("reader.scope.clear")}
          </button>
        </p>
      )}

      <label className="dga-field-label" htmlFor="composer-subject">
        {t("assistant.compose.label")}
      </label>
      <textarea
        id="composer-subject"
        className="dga-control"
        value={instruction}
        maxLength={limit}
        rows={3}
        required
        placeholder={t("assistant.compose.placeholder")}
        aria-describedby="composer-help"
        {...(tooLong ? { "aria-invalid": true as const } : {})}
        onChange={(event) => setInstruction(event.currentTarget.value)}
      />
      <p id="composer-help" className="dga-help">
        {t("assistant.compose.help")}
        {scope === null ? null : ` ${t("reader.scope.help")}`}
      </p>

      <div className="composer-foot">
        {/* The composed length, not the typed length: the contract bounds the composed string,
            and the marker is part of it. */}
        <span className="composer-count">
          {subject.length}/{MAX_SUBJECT}
        </span>
        <button
          className="dga-button dga-button--primary press"
          type="submit"
          disabled={pending || tooLong || empty}
        >
          {pending ? t("assistant.compose.submitting") : t("assistant.compose.submit")}
        </button>
      </div>

      <p role="alert" className={messageKey !== null || tooLong ? "dga-error-text" : ""}>
        {tooLong ? t("assistant.compose.tooLong") : messageKey !== null ? t(messageKey) : null}
      </p>
    </form>
  );
}
