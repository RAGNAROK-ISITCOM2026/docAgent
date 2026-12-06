"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { EmptyPanel } from "@/components/Panels";
import type { ExportManifest } from "@/lib/contracts";
import { formatBytes, formatDateTime, formatInteger, shortHash } from "@/lib/format";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

type Phase =
  | { kind: "idle" }
  | { kind: "checking" }
  /** `rendering`: still being written, polled. `pending`: polling gave up; the reader asks. */
  | { kind: "absent"; reason: "pending" | "rendering" }
  /** Settled without a file: the render failed, or this format cannot carry this locale. */
  | { kind: "settled"; reason: "failed" | "unavailable" }
  | { kind: "ready"; manifest: ExportManifest }
  | { kind: "error"; messageKey: string };

/** What one manifest answer means for this panel. Pure, so it is tested without a DOM. */
export type ManifestAnswer =
  | { kind: "ready" }
  | { kind: "rendering" }
  | { kind: "failed" }
  | { kind: "unavailable" }
  | { kind: "error"; messageKey: string };

/**
 * `GET /exports/{id}/manifest` answers 409 for three different things, told apart by the BFF's
 * stable fields: `retryable: true` is a render still in flight (poll again), `render_failed` is a
 * worker that settled the export as failed, and any other 409 is the renderer refusing this
 * format for this locale (Arabic PDF). Only the first is worth asking again.
 */
export function classifyManifestAnswer(status: number, body: unknown): ManifestAnswer {
  if (status >= 200 && status < 300) return { kind: "ready" };
  const fields = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {};
  if (status === 409) {
    if (fields["retryable"] === true) return { kind: "rendering" };
    return fields["code"] === "render_failed" ? { kind: "failed" } : { kind: "unavailable" };
  }
  return {
    kind: "error",
    // A catalogue key only. Upstream text never reaches the screen.
    messageKey: typeof fields["message_key"] === "string" ? fields["message_key"] : "error.unexpected",
  };
}

/** Polls before giving up: about seven minutes in all, which covers a render on a busy VPS. */
export const MAX_POLLS = 30;

/** 2 s, 4 s, 8 s, then every 15 s: quick for the common case, gentle on the API for a slow one. */
export function pollDelayMs(attempt: number): number {
  return Math.min(2000 * 2 ** Math.max(0, attempt), 15_000);
}

/**
 * A download is offered only when the manifest carries a reference that is present, not revoked
 * and not expired.
 *
 * The reference itself is never rendered and never put in a URL. The contract is explicit that
 * there is no field for a durable or shareable link "because an export link that outlives its
 * authorisation is an uncontrolled copy" — so this function decides whether the *affordance*
 * appears, and the API mints the actual one-shot grant when the BFF asks for the bytes.
 */
function downloadable(manifest: ExportManifest): { ok: boolean; expiresAt: string | null } {
  const reference = manifest.download;
  if (!reference || reference.revoked === true) return { ok: false, expiresAt: null };
  const expiry = Date.parse(reference.expires_at);
  // An unparseable expiry fails closed: an unbounded link is the thing the schema forbids.
  if (!Number.isFinite(expiry) || expiry <= Date.now()) {
    return { ok: false, expiresAt: null };
  }
  return { ok: true, expiresAt: reference.expires_at };
}

/**
 * The exported file and its manifest.
 *
 * The manifest is fetched first and the download link only appears once it exists. That order is
 * the point rather than an implementation detail: the manifest is what makes the file checkable
 * — it names the exact document versions the export rests on and the hash of the stored bytes —
 * so offering a download without one would be offering a file nobody could verify.
 *
 * Four fields are deliberately **not** rendered. `artifact_ref` is an object-storage key: an
 * internal location, not something a reader can act on. `download.reference` is a grant, and a
 * grant on a screen is a grant in a screenshot. `tenant_id` is an identifier the browser is
 * never given. `review.reviewer_id` is a pseudonymous id — the decision and its date are the
 * facts a reader needs; who, specifically, is an audit question answered in the journal.
 *
 * It checks once on mount and then polls, with back-off, only while the answer is "still
 * rendering" (a retryable 409). A failed or refused render, a 404 and a ready manifest all stop it,
 * and so does `MAX_POLLS`: after that the reader asks again with the button, so a stuck queue never
 * turns this page into a load generator.
 */
export function ExportArtifact({
  exportId,
  locale,
}: {
  exportId: string;
  locale: Locale;
}) {
  const t = translator(locale);
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const check = useCallback(
    async (attempt: number) => {
      if (timer.current !== null) clearTimeout(timer.current);
      timer.current = null;
      if (attempt === 0) setPhase({ kind: "checking" });
      const response = await fetch(`/api/exports/${encodeURIComponent(exportId)}/manifest`);
      const body: unknown = await response.json().catch(() => null);
      const answer = classifyManifestAnswer(response.status, body);

      switch (answer.kind) {
        case "ready":
          setPhase({ kind: "ready", manifest: body as ExportManifest });
          return;
        case "rendering":
          if (attempt + 1 >= MAX_POLLS) {
            setPhase({ kind: "absent", reason: "pending" });
            return;
          }
          setPhase({ kind: "absent", reason: "rendering" });
          timer.current = setTimeout(() => void check(attempt + 1), pollDelayMs(attempt));
          return;
        case "failed":
        case "unavailable":
          setPhase({ kind: "settled", reason: answer.kind });
          return;
        case "error":
          setPhase({ kind: "error", messageKey: answer.messageKey });
      }
    },
    [exportId],
  );

  useEffect(() => {
    void check(0);
    return () => {
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, [check]);

  const manifest = phase.kind === "ready" ? phase.manifest : null;
  const issues = manifest?.validation?.issues ?? [];
  const unsupported = manifest?.unsupported_section_ids ?? [];
  const grant = manifest ? downloadable(manifest) : { ok: false, expiresAt: null };

  return (
    <section className="review-export stack" aria-labelledby="artifact-title">
      <h3 id="artifact-title">{t("review.artifact.title")}</h3>
      <p className="dga-help">{t("review.artifact.lead")}</p>

      <div className="form-actions">
        <button
          type="button"
          className="dga-button press"
          onClick={() => void check(0)}
          disabled={phase.kind === "checking"}
        >
          {phase.kind === "checking" ? t("review.artifact.checking") : t("review.artifact.check")}
        </button>
      </div>

      {phase.kind === "absent" ? (
        <EmptyPanel
          title={t(`review.artifact.${phase.reason}.title`)}
          body={t(`review.artifact.${phase.reason}.body`)}
        />
      ) : null}

      {phase.kind === "settled" ? (
        <EmptyPanel
          title={t(`review.artifact.${phase.reason}.title`)}
          body={t(`review.artifact.${phase.reason}.body`)}
        />
      ) : null}

      {phase.kind === "error" ? (
        <p role="alert" className="dga-error-text">
          {t(phase.messageKey)}
        </p>
      ) : null}

      {manifest ? (
        <>
          {/* Disclosed first, not buried in the table. The manifest keeps these precisely so an
              export cannot look cleaner than its evidence, and neither should this panel. */}
          {unsupported.length > 0 ? (
            <div className="gap" role="status">
              <div className="section-head">
                <h4>{t("review.artifact.unsupported")}</h4>
              </div>
              <p>
                {t("review.artifact.unsupported.count", {
                  count: formatInteger(locale, unsupported.length),
                })}
              </p>
            </div>
          ) : null}

          <div className="table-scroll">
            <table>
              <caption className="muted">{t("review.artifact.title")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("review.artifact.column.field")}</th>
                  <th scope="col">{t("review.artifact.column.value")}</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <th scope="row">{t("review.artifact.format")}</th>
                  <td>{t(`review.export.format.${manifest.format}`)}</td>
                </tr>
                {manifest.locale ? (
                  <tr>
                    <th scope="row">{t("review.artifact.locale")}</th>
                    <td className="nowrap">
                      <code>{manifest.locale}</code>
                    </td>
                  </tr>
                ) : null}
                <tr>
                  <th scope="row">{t("review.artifact.size")}</th>
                  <td className="num nowrap">
                    {t("review.artifact.size.mib", {
                      count: formatBytes(locale, manifest.byte_size),
                    })}
                  </td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.hash")}</th>
                  <td>
                    {/* Truncated: enough to compare two files, short enough to read aloud. */}
                    <code className="nowrap">{shortHash(manifest.content_hash)}</code>
                    <p className="dga-help">{t("review.artifact.hash.help")}</p>
                  </td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.citations")}</th>
                  <td>
                    {/* An export without provenance is not a DocAgent export, so `false` is
                        spelled out as what it costs rather than rendered as a bare "No". */}
                    {manifest.include_citations === false
                      ? t("review.artifact.citations.absent")
                      : t("review.artifact.citations.count", {
                          count: formatInteger(locale, manifest.citation_count ?? 0),
                        })}
                  </td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.sources")}</th>
                  <td className="num nowrap">
                    {t("review.artifact.sources.count", {
                      count: formatInteger(locale, manifest.sources.length),
                    })}
                  </td>
                </tr>
                {typeof manifest.section_count === "number" ? (
                  <tr>
                    <th scope="row">{t("review.artifact.sections")}</th>
                    <td className="num nowrap">
                      {formatInteger(locale, manifest.section_count)}
                    </td>
                  </tr>
                ) : null}
                <tr>
                  <th scope="row">{t("review.artifact.redacted")}</th>
                  <td>{manifest.redacted ? t("review.artifact.yes") : t("review.artifact.no")}</td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.validation")}</th>
                  <td>
                    {manifest.validation.valid
                      ? t("review.artifact.validation.valid", {
                          schema: manifest.validation.schema_id,
                        })
                      : t("review.artifact.validation.invalid", {
                          count: formatInteger(locale, manifest.validation.error_count),
                          schema: manifest.validation.schema_id,
                        })}
                    {issues.length > 0 ? (
                      <ul>
                        {issues.map((issue) => (
                          <li key={`${issue.code}:${issue.pointer}`}>
                            {/* Code and pointer only. The schema carries no offending value on
                                purpose, so there is no document text to render here. */}
                            <code>{issue.code}</code> <code>{issue.pointer}</code>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.review")}</th>
                  <td>
                    {/* The decision and when. Not the reviewer id: a pseudonymous identifier
                        belongs in the audit journal, not on a reader's screen. */}
                    {t(`review.decision.${manifest.review.decision}`)}{" "}
                    {t("review.artifact.review.on", {
                      date: formatDateTime(locale, manifest.review.decided_at),
                    })}
                  </td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.exported")}</th>
                  <td className="nowrap">{formatDateTime(locale, manifest.exported_at)}</td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.expires")}</th>
                  <td>
                    {manifest.expires_at
                      ? formatDateTime(locale, manifest.expires_at)
                      : t("review.artifact.expires.never")}
                  </td>
                </tr>
                <tr>
                  <th scope="row">{t("review.artifact.contract")}</th>
                  <td>
                    <code className="nowrap">{manifest.contract_version}</code>
                    <p className="dga-help">{t("review.artifact.contract.help")}</p>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          {grant.ok ? (
            <div className="stack-tight">
              {/* A same-origin `/api/*` link, so the browser does the transfer and this component
                  never holds the bytes. The BFF sets `attachment`, `nosniff` and a constant
                  filename, and the ACL is re-checked upstream at download time — so this link can
                  legitimately answer 403 or 404 after a freeze or an erasure. */}
              <div className="form-actions">
                <a
                  className="dga-button dga-button--primary press"
                  href={`/api/exports/${encodeURIComponent(exportId)}`}
                  download
                >
                  {t("review.artifact.download")}
                </a>
              </div>
              {grant.expiresAt ? (
                <p className="dga-help">
                  {t("review.artifact.download.expires", {
                    date: formatDateTime(locale, grant.expiresAt),
                  })}
                </p>
              ) : null}
            </div>
          ) : (
            <EmptyPanel
              title={t("review.artifact.download.unavailable.title")}
              body={t("review.artifact.download.unavailable.body")}
            />
          )}
        </>
      ) : null}
    </section>
  );
}
