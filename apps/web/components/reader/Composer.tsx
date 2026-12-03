"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

/** api-v1.yaml constrains JobRequest.subject to 2000 characters. */
const MAX = 2000;

/**
 * The reader's own question, sent as `JobRequest.subject` with an agent run.
 *
 * The contract is explicit that the subject must come from the user and is never logged, so
 * nothing here is prefilled from the document and no suggestion is derived from its content —
 * a question composed out of retrieved text would let a document write its own instruction.
 */
export function Composer({ documentId, locale }: { documentId: string; locale: Locale }) {
  const t = translator(locale);
  const router = useRouter();
  const [subject, setSubject] = useState("");
  const [pending, setPending] = useState(false);
  const [messageKey, setMessageKey] = useState<string | null>(null);
  const [writeKey, rotateWriteKey] = useWriteKey();

  const tooLong = subject.length > MAX;

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (tooLong || subject.trim().length === 0) return;
    setPending(true);
    setMessageKey(null);

    const response = await fetch("/api/jobs", {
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

    const body: unknown = await response.json().catch(() => null);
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
    setSubject("");
    rotateWriteKey();
    // Back to the document with its run attached, so the agents' work appears
    // beside the document it was done on rather than on a separate page.
    if (typeof runId === "string") {
      router.push(`/workspace/${encodeURIComponent(documentId)}?run=${runId}`);
    } else {
      router.refresh();
    }
  }

  return (
    <form className="composer" onSubmit={submit}>
      <label className="dga-field-label" htmlFor="composer-subject">
        {t("assistant.compose.label")}
      </label>
      <textarea
        id="composer-subject"
        className="dga-control"
        value={subject}
        maxLength={MAX}
        rows={3}
        placeholder={t("assistant.compose.placeholder")}
        aria-describedby="composer-help"
        {...(tooLong ? { "aria-invalid": true as const } : {})}
        onChange={(event) => setSubject(event.currentTarget.value)}
      />
      <p id="composer-help" className="dga-help">
        {t("assistant.compose.help")}
      </p>

      <div className="composer-foot">
        <span className="composer-count">
          {subject.length}/{MAX}
        </span>
        <button
          className="dga-button dga-button--primary press"
          type="submit"
          disabled={pending || tooLong || subject.trim().length === 0}
        >
          {pending ? t("assistant.compose.submitting") : t("assistant.compose.submit")}
        </button>
      </div>

      <p role="alert" className={messageKey ? "dga-error-text" : ""}>
        {messageKey ? t(messageKey) : null}
      </p>
    </form>
  );
}
