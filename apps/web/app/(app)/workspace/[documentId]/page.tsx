import type { CSSProperties } from "react";
import { notFound } from "next/navigation";
import Link from "next/link";
import { CitationLink, QuarantineBanner } from "@/components/ui";
import { ErrorPanel } from "@/components/Panels";
import { Assistant } from "@/components/reader/Assistant";
import { DocumentText } from "@/components/DocumentText";
import { SelectableBlock } from "@/components/reader/SelectableBlock";
import { RefreshWhilePending } from "@/components/workspace/RefreshWhilePending";
import { StartRun } from "@/components/workspace/StartRun";
import { latestRunId } from "@/lib/bff/runs";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";
import { asMessageKey } from "@/lib/sanitize";
import { formatDateTime, formatInteger, shortHash } from "@/lib/format";
import type {
  Document,
  DocumentTextPayload,
  DocumentVersion,
  Report,
  Run,
} from "@/lib/contracts";

export const dynamic = "force-dynamic";

// Opaque run id, per ADR 0019; still validated, so the value cannot be shaped into a path.
const RUN_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

/**
 * The reader: the document in the measure, what the agents did to it in the margin.
 *
 * `?run=` names which run's work to show. It is validated for shape here, so the value cannot
 * be shaped into an upstream path — the same guard the review surface uses for `baseline`.
 * Without it, the newest agent run on this document is shown (`GET /jobs?document_id=`, see
 * `lib/bff/runs.ts`), so a document's work does not disappear when the URL loses its query.
 */
const PENDING_STATES = new Set(["quarantined", "scanning", "accepted", "extracting"]);

export default async function DocumentPage({
  params,
  searchParams,
}: {
  params: Promise<{ documentId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { documentId } = await params;
  const query = await searchParams;
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  const viewer = await serverViewer();

  const rawRun = query["run"];
  const explicitRun = typeof rawRun === "string" && RUN_ID.test(rawRun) ? rawRun : null;
  const runId = explicitRun ?? (await latestRunId(session, documentId));

  const path = `/documents/${encodeURIComponent(documentId)}`;
  const [document, versions, run, report] = await Promise.all([
    read<Document>(session, path),
    read<DocumentVersion[]>(session, `${path}/versions`),
    runId === null ? Promise.resolve(null) : read<Run>(session, `/runs/${runId}`),
    runId === null ? Promise.resolve(null) : read<Report>(session, `/reports/${runId}`),
  ]);

  if (!document.ok) {
    // 404 covers absent and not-readable alike; the surface does not try to tell them apart.
    if (document.error.status === 404) notFound();
    return <ErrorPanel error={document.error} t={t} />;
  }

  const data = document.data;
  const quarantined = data.state === "quarantined" || data.state === "scanning";
  const dir = directionOf(locale);
  const sections = report?.ok ? report.data.sections : [];

  // The extracted text of the newest version. Fetched after the document read rather than
  // beside it: the text route is only meaningful once the document is readable, and a
  // quarantined document must not have its bytes requested at all. A 404 here is the honest
  // "accepted but not yet extracted" answer, so it renders the waiting line, not an error.
  const newest = versions.ok ? (versions.data[0] ?? null) : null;
  const extracted =
    newest === null || quarantined
      ? null
      : await read<DocumentTextPayload>(
          session,
          `${path}/versions/${encodeURIComponent(newest.version_id)}/text`,
        );
  const extractedPages = extracted?.ok ? extracted.data.pages : [];

  return (
    <div className="stack">
      <RefreshWhilePending active={PENDING_STATES.has(data.state)} />
      <div className="page-head motion-rise">
        {/* The reference is the content hash, never the filename. */}
        <h1>
          <code>{shortHash(data.content_hash)}</code>
        </h1>
        <dl className="meta-row">
          <div className="meta-item">
            <dt className="meta-label">{t("workspace.list.column.state")}</dt>
            <dd className="meta-value">{t(`document.state.${data.state}`)}</dd>
          </div>
          <div className="meta-item">
            <dt className="meta-label">{t("workspace.list.column.sensitivity")}</dt>
            <dd className="meta-value">
              {t(`workspace.upload.sensitivity.${data.sensitivity}`)}
            </dd>
          </div>
          <div className="meta-item">
            <dt className="meta-label">{t("workspace.list.column.pages")}</dt>
            <dd className="meta-value">{formatInteger(locale, data.page_count ?? null)}</dd>
          </div>
          <div className="meta-item">
            <dt className="meta-label">{t("workspace.list.column.rag")}</dt>
            <dd className="meta-value">
              {data.rag_enabled
                ? t("workspace.list.rag.enabled")
                : t("workspace.list.rag.disabled")}
            </dd>
          </div>
          <div className="meta-item">
            <dt className="meta-label">{t("workspace.list.column.created")}</dt>
            <dd className="meta-value">{formatDateTime(locale, data.created_at)}</dd>
          </div>
        </dl>
        <p className="muted">{t("workspace.list.rag.explanation")}</p>
      </div>

      {data.needs_review ? <p className="notice">{t("workspace.list.needsReview")}</p> : null}

      {/* A quarantined document offers no action at all: fail closed, visibly. */}
      {quarantined ? (
        <QuarantineBanner
          /* `scanning` IS the scan, so `scan_pending` is provably right. Anything else is
             withheld: `Document` has no reason field, and this line used to assert
             "Antivirus indisponible" for every held document — true only while no scanner
             existed, and wrong the moment one did. */
          reason={data.state === "scanning" ? "scan_pending" : "reason_undisclosed"}
          document={{ document_id: data.document_id, version_id: data.content_hash }}
        />
      ) : null}

      <div className="reader">
        <div className="reader-main">
          <article className="paper motion-rise" style={{ "--i": 1 } as CSSProperties}>
            <div className="paper-head">
              <h2>{t("reader.extract.title")}</h2>
              {run?.ok ? (
                <span className="subtle">{t(`run.state.${run.data.state}`)}</span>
              ) : null}
            </div>

            {/* The document itself, before anything an agent said about it. Each block is
                untrusted content and goes through the one sanitizing renderer, carrying its
                own language so a bilingual page keeps per-block direction. */}
            {extractedPages.map((page) => (
              <section className="paper-section" key={`page-${page.page_number}`}>
                <div className="paper-body">
                  {page.needs_review ? (
                    <p className="notice">{t("workspace.list.needsReview")}</p>
                  ) : null}
                  {/* Selectable, not merely rendered: clicking a block makes it the scope of
                      the next question, which is what `ScopePicker` in the aside then reports.
                      `SelectableBlock` existed and was wired to nothing, because until the text
                      route landed no surface had blocks to attach it to.

                      The scope is a LOCATOR — page and block id — never the passage. That is
                      the whole point of `blockScope`: a subject composed from document text
                      would let a document write its own instruction. */}
                  {page.blocks.map((block) => (
                    <SelectableBlock
                      key={block.block_id}
                      documentId={documentId}
                      provenance={{
                        page_number: page.page_number,
                        block_id: block.block_id,
                      }}
                      value={block.text}
                      language={block.language ?? null}
                      fallbackDir={dir}
                      locale={locale}
                    />
                  ))}
                </div>
                <div className="apparatus">
                  <span className="apparatus-ref" aria-hidden="true">
                    p.{page.page_number}
                  </span>
                </div>
              </section>
            ))}

            {extractedPages.length === 0 && sections.length === 0 ? (
              <p className="muted">{t("reader.extract.empty")}</p>
            ) : (
              sections.map((section, index) => {
                const titleKey = asMessageKey(section.title_key);
                const heading = titleKey ? t(titleKey) : section.section_id;
                // The margin: a section mark and every page/block reference the section
                // cites. No handler is given, so each renders as a reference, not a control.
                const apparatus = (
                  <div className="apparatus">
                    <span className="apparatus-ref" aria-hidden="true">
                      §{index + 1}
                    </span>
                    {section.citations.map((citation, position) => (
                      <CitationLink
                        key={`${citation.page_number}-${citation.block_id}-${position}`}
                        provenance={citation}
                        compact
                      />
                    ))}
                  </div>
                );
                const stagger = { "--i": index } as CSSProperties;

                // An unsupported section is a gap: outlined, labelled, never collapsed and
                // never filled with generated prose. The absence of evidence is the finding,
                // and a paragraph beside it would read as a confident claim — so `body` is
                // not rendered here even if the API sent one.
                if (section.status === "unsupported") {
                  return (
                    <section className="paper-section" key={section.section_id} style={stagger}>
                      <div className="paper-body gap">
                        <h3>{heading}</h3>
                        <p>
                          <strong>{t("review.section.unsupported.title")}</strong>
                        </p>
                        <p>{t("review.section.unsupported.body")}</p>
                      </div>
                      {apparatus}
                    </section>
                  );
                }

                return (
                  <section className="paper-section" key={section.section_id} style={stagger}>
                    <div className="paper-body">
                      <h3>{heading}</h3>
                      {/* Model and document text go through the one sanitizing renderer. */}
                      <DocumentText value={section.body} fallbackDir={dir} />
                    </div>
                    {apparatus}
                  </section>
                );
              })
            )}
          </article>

          {viewer?.can.run && !quarantined ? (
            <section className="stack-tight" aria-labelledby="run-actions">
              <div className="section-head">
                <h2 id="run-actions">{t("workspace.run.title")}</h2>
              </div>
              <div className="row">
                {/* Only `agent`. `POST /jobs` creates an agent run and nothing else, and the
                    API's own schema says why: an OCR message needs `version_id` and
                    `object_ref`, "which only the upload path knows", so a `kind: "ocr"` body is
                    refused in validation. The button posting it existed and could therefore
                    only ever fail — it rendered "Données invalides." every time, which is the
                    control-that-cannot-act this codebase refuses elsewhere by name. */}
                <StartRun
                  documentId={documentId}
                  locale={locale}
                  kind="agent"
                  labelKey="workspace.run.agent"
                />
              </div>
              <p className="muted">{t("workspace.run.ocrAutomatic")}</p>
            </section>
          ) : null}

          <section className="stack-tight" aria-labelledby="versions-title">
            <div className="section-head">
              <h2 id="versions-title">{t("workspace.versions.title")}</h2>
            </div>
            {versions.ok && (versions.data ?? []).length > 0 ? (
              <div className="table-scroll">
                <table>
                  <caption>{t("workspace.versions.title")}</caption>
                  <thead>
                    <tr>
                      <th scope="col">{t("workspace.versions.column.version")}</th>
                      <th scope="col">{t("review.citation.hash")}</th>
                      <th scope="col">{t("workspace.list.column.created")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {versions.data.map((version) => (
                      <tr key={version.version_id}>
                        <th scope="row">
                          <code>{version.version_id}</code>
                        </th>
                        <td>
                          <code>{shortHash(version.content_hash)}</code>
                        </td>
                        <td>{formatDateTime(locale, version.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="muted">{t("workspace.versions.empty")}</p>
            )}
          </section>

          {/* Document-scoped surfaces, plus the selected run's review and audit. The Editor gets
              `?run=` so it shows the same run this reader shows. */}
          <p className="page-actions">
            <Link className="dga-button dga-button--ghost press" href="/workspace">
              {t("app.nav.workspace")}
            </Link>
            <Link
              className="dga-button dga-button--ghost press"
              href={`/analysis/${encodeURIComponent(documentId)}`}
            >
              {t("analysis.open")}
            </Link>
            <Link
              className="dga-button dga-button--ghost press"
              href={
                runId === null
                  ? `/editor/${encodeURIComponent(documentId)}`
                  : `/editor/${encodeURIComponent(documentId)}?run=${encodeURIComponent(runId)}`
              }
            >
              {t("editor.open")}
            </Link>
            {runId !== null && run?.ok ? (
              <>
                <Link
                  className="dga-button dga-button--ghost press"
                  href={`/review/${encodeURIComponent(runId)}`}
                >
                  {run.data.state === "completed"
                    ? t("document.run.export")
                    : t("document.run.review")}
                </Link>
                <Link
                  className="dga-button dga-button--ghost press"
                  href={`/audit/${encodeURIComponent(runId)}`}
                >
                  {t("audit.open")}
                </Link>
              </>
            ) : null}
          </p>
        </div>

        <Assistant
          documentId={documentId}
          run={run?.ok ? run.data : null}
          report={report?.ok ? report.data : null}
          locale={locale}
          t={t}
          canRun={viewer?.can.run === true && !quarantined}
        />
      </div>
    </div>
  );
}
