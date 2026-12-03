"use client";

import { useState } from "react";
import { ExportArtifact } from "@/components/review/ExportArtifact";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { EXPORT_FORMAT_VALUES } from "@/lib/contracts";

type Phase =
  | { kind: "idle" }
  | { kind: "sending" }
  /**
   * `exportId` is the queued job's own id: the contract defines `export_id` as "the id of the job
   * that `POST /exports` returned", so one accepted request is one export and a repeat is a new
   * version. The response body used to be discarded, which is why the surface could queue a
   * render and then had no way to name it again.
   */
  | { kind: "queued"; exportId: string | null }
  | { kind: "error"; messageKey: string };

/**
 * Requests an export of this run's reviewed result.
 *
 * It lives on the review surface because that is where the thing being exported is: the API
 * refuses with `conflict` until the result has been reviewed, so an export control anywhere
 * before the decision would offer an action that cannot succeed.
 *
 * The button queues a job and says so. It does not produce a file and does not pretend to: a
 * render runs in a worker, and `api-v1.yaml` publishes no download path yet, so claiming a
 * ready document here would be a claim about something that has not happened. Nothing heavy
 * runs in the route handler either — `POST /exports` returns as soon as the work is durable.
 */
export function ExportForm({
  runId,
  locale,
  canExport,
}: {
  runId: string;
  locale: Locale;
  canExport: boolean;
}) {
  const t = translator(locale);
  const [format, setFormat] = useState<(typeof EXPORT_FORMAT_VALUES)[number]>("pdf");
  const [includeCitations, setIncludeCitations] = useState(true);
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [writeKey, rotateWriteKey] = useWriteKey();

  const forbidden = (
    <p className="review-decision__lock">
      <svg viewBox="0 0 16 16" aria-hidden="true" className="review-glyph">
        <rect x="3" y="7" width="10" height="7" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
        <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
      </svg>
      {t("review.export.forbidden")}
    </p>
  );

  // An affordance flag, not an authorisation: the API re-decides EXPORT_CREATE regardless.
  if (!canExport) {
    return <div className="review-decision review-export review-decision--locked">{forbidden}</div>;
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPhase({ kind: "sending" });

    const response = await fetch("/api/exports", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: runId,
        format,
        include_citations: includeCitations,
        // The locale the reader is actually reading in; there is no separate control for it.
        locale,
        // Stable across every attempt at this one export, so a double submit renders once.
        idempotency_key: writeKey(),
      }),
    });

    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null);
      setPhase({
        kind: "error",
        // A catalogue key only. Upstream text never reaches the screen.
        messageKey:
          typeof body === "object" && body !== null && "message_key" in body
            ? String((body as { message_key: unknown }).message_key)
            : "error.unexpected",
      });
      return;
    }

    // The queued `Job`. Only `job_id` is read, and it is treated as opaque (ADR 0019): the BFF
    // re-validates its shape, and nothing here parses anything out of it.
    const job: unknown = await response.json().catch(() => null);
    const exportId =
      typeof job === "object" && job !== null && typeof (job as { job_id?: unknown }).job_id === "string"
        ? (job as { job_id: string }).job_id
        : null;

    setPhase({ kind: "queued", exportId });
    rotateWriteKey();
  }

  return (
    <>
    <form className="review-decision review-export" onSubmit={submit} aria-labelledby="export-title">
      <h2 id="export-title" className="review-rail__title">{t("review.export.title")}</h2>

      <div className="field">
        <label className="dga-field-label" htmlFor="export-format">
          {t("review.export.format")}
        </label>
        <select
          id="export-format"
          className="dga-control"
          value={format}
          onChange={(event) =>
            setFormat(event.currentTarget.value as (typeof EXPORT_FORMAT_VALUES)[number])
          }
        >
          {EXPORT_FORMAT_VALUES.map((value) => (
            <option key={value} value={value}>
              {t(`review.export.format.${value}`)}
            </option>
          ))}
        </select>
      </div>

      <div className="field">
        <label className="review-export__check">
          <input
            type="checkbox"
            checked={includeCitations}
            onChange={(event) => setIncludeCitations(event.currentTarget.checked)}
            aria-describedby="export-citations-help"
          />
          <span>{t("review.export.citations")}</span>
        </label>
        {/* Citations are the default. Turning them off is allowed and named for what it is. */}
        <p id="export-citations-help" className="dga-help">
          {includeCitations
            ? t("review.export.citationsHelp")
            : t("review.export.citationsWarning")}
        </p>
      </div>

      <button className="dga-button" type="submit" disabled={phase.kind === "sending"}>
        {phase.kind === "sending" ? t("review.export.sending") : t("review.export.submit")}
      </button>

      <div className="form-feedback">
        <p role="status" aria-live="polite" className={phase.kind === "queued" ? "notice" : ""}>
          {phase.kind === "queued" ? t("review.export.queued") : null}
        </p>
        <p role="alert" className={phase.kind === "error" ? "dga-error-text" : ""}>
          {phase.kind === "error" ? t(phase.messageKey) : null}
        </p>
      </div>
    </form>

    {/* Outside the form, not inside it: the artefact panel owns a button and a download link,
        and nesting a form inside a form is invalid HTML. It appears only once a render has been
        queued, because `export_id` is that job's id and there is nothing to ask about before. */}
    {phase.kind === "queued" && phase.exportId !== null ? (
      <ExportArtifact exportId={phase.exportId} locale={locale} />
    ) : null}
    </>
  );
}
