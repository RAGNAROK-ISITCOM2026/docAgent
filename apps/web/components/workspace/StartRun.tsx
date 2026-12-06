"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

/**
 * Creates a job and returns to the document with that run selected (`?run=`), the same place the
 * Composer lands: the reader shows the run's live progress and then its report beside the text.
 * `/runs/{id}` is not used because `Run` carries no `document_id`, so that page cannot link back.
 * The click returns as soon as the API has queued the work; progress arrives on the AG-UI stream.
 */
export function StartRun({
  documentId,
  locale,
  labelKey,
  kind,
}: {
  documentId: string;
  locale: Locale;
  labelKey: string;
  /**
   * `agent` only. `POST /jobs` is the agent-run route: `app/jobs/schemas.py` narrows its `kind`
   * to `Literal[JobKind.AGENT]` and the contract's enum is `[agent]`, because the other three
   * kinds are created by the routes that own their inputs — `POST /documents`, `POST /exports`,
   * `POST /privacy/rights-requests`. This used to accept `"ocr"` too, which made a 422 the only
   * possible outcome of that button.
   */
  kind: "agent";
}) {
  const t = translator(locale);
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [messageKey, setMessageKey] = useState<string | null>(null);
  const [writeKey, rotateWriteKey] = useWriteKey();

  async function start() {
    setPending(true);
    setMessageKey(null);

    let response: Response;
    let body: unknown;
    try {
      response = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind,
          document_id: documentId,
          // Stable across every attempt at this one start, so a retry cannot queue the work
          // twice. The BFF turns it into the `Idempotency-Key` header the API deduplicates on.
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

    rotateWriteKey();
    router.push(`/workspace/${encodeURIComponent(documentId)}?run=${encodeURIComponent(runId)}`);
  }

  return (
    <div className="stack-tight">
      <button className="dga-button start-run" type="button" onClick={start} disabled={pending}>
        <svg
          className="dga-icon"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinejoin="round"
          aria-hidden="true"
          focusable="false"
        >
          <path d="M7 5l12 7-12 7z" />
        </svg>
        {pending ? t("workspace.run.starting") : t(labelKey)}
      </button>
      <p role="alert" className={messageKey ? "dga-error-text" : ""}>
        {messageKey ? t(messageKey) : null}
      </p>
    </div>
  );
}
