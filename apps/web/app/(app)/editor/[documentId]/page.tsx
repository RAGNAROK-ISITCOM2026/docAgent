import Link from "next/link";
import { notFound } from "next/navigation";
import { EmptyPanel, ErrorPanel } from "@/components/Panels";
import { PatchWorkbench } from "@/components/editor/PatchWorkbench";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { formatDateTime, shortHash } from "@/lib/format";
import type { Document, DocumentVersion, Report } from "@/lib/contracts";

/**
 * Editor.
 *
 * Three things the Spec-12 Editor is supposed to do, in three different states:
 *
 *  1. **Version history — works.** `GET /documents/{document_id}/versions` is published and
 *     implemented, so the versions table is real data: version id, content hash, created at.
 *  2. **Per-block accept/reject — a working view that records nothing.** The diff is real (two
 *     authorised reads of `GET /reports/{run_id}`) and the decisions are real component state,
 *     but `packages/contracts` publishes no patch schema, so there is nothing to submit them
 *     against. `PatchWorkbench` says so above the diff rather than offering a control that would
 *     silently drop a reviewer's work.
 *  3. **Version restore — absent, and named as absent.** `api-v1.yaml` has no restore path and
 *     no write of any kind on a version. A button here would do nothing at all.
 *
 * Which two reports to diff is addressed explicitly through `?run=` and `?baseline=`, both
 * shape-validated. There is deliberately no "latest run for this document" guess: `Job` carries
 * `run_id` but no `document_id` and `/jobs` takes no filter, so the app cannot resolve one
 * without inventing a relationship the contract does not express — the same decision the reader
 * surface already made.
 */
export const dynamic = "force-dynamic";

/** Opaque ids, per ADR 0019: shape and length only, nothing parsed out of either. */
const ID = /^[A-Za-z0-9_.:-]{1,64}$/;

function queryId(value: string | string[] | undefined): string | null {
  return typeof value === "string" && ID.test(value) ? value : null;
}

export default async function EditorPage({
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
  if (!ID.test(documentId)) notFound();
  const viewer = await serverViewer();

  const runId = queryId(query["run"]);
  const baselineId = queryId(query["baseline"]);

  const [document, versions, report, baseline] = await Promise.all([
    read<Document>(session, `/documents/${encodeURIComponent(documentId)}`),
    read<DocumentVersion[]>(session, `/documents/${encodeURIComponent(documentId)}/versions`),
    runId === null
      ? Promise.resolve(null)
      : read<Report>(session, `/reports/${encodeURIComponent(runId)}`),
    baselineId === null
      ? Promise.resolve(null)
      : read<Report>(session, `/reports/${encodeURIComponent(baselineId)}`),
  ]);

  // The contract returns a bare array for versions; a non-array upstream body yields no rows
  // rather than a crash, and the panel below then says the history is empty.
  const versionRows: DocumentVersion[] =
    versions.ok && Array.isArray(versions.data) ? versions.data : [];

  return (
    <div className="stack">
      <div className="page-head motion-rise">
        <p className="page-eyebrow">
          <Link className="ref-link" href={`/workspace/${encodeURIComponent(documentId)}`}>
            {t("editor.backToDocument")}
          </Link>
        </p>
        <h1>{t("editor.title")}</h1>
        <p className="page-lead">{t("editor.lead")}</p>
        {document.ok ? (
          <div className="meta-row">
            <span className="meta-item">
              <span className="meta-label">{t("analysis.document.state")}</span>
              <span className="meta-value state-text" data-state={document.data.state}>
                {t(`document.state.${document.data.state}`)}
              </span>
            </span>
          </div>
        ) : null}
      </div>

      {/* An affordance note, not a gate: the API re-decides every write regardless. */}
      {viewer?.can.run !== true ? <p className="note">{t("editor.editorOnly")}</p> : null}

      <section className="stack-tight" aria-labelledby="editor-versions-title">
        <div className="section-head">
          <h2 id="editor-versions-title">{t("editor.versions.title")}</h2>
          <span className="num">{String(versionRows.length)}</span>
        </div>

        {!versions.ok ? (
          <ErrorPanel error={versions.error} t={t} />
        ) : versionRows.length === 0 ? (
          <EmptyPanel
            title={t("editor.versions.none.title")}
            body={t("editor.versions.none.body")}
          />
        ) : (
          <div className="table-scroll">
            <table>
              <caption className="eval-table__caption">{t("editor.versions.title")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("editor.versions.column.version")}</th>
                  <th scope="col">{t("editor.versions.column.hash")}</th>
                  <th scope="col">{t("editor.versions.column.created")}</th>
                </tr>
              </thead>
              <tbody>
                {versionRows.map((version) => (
                  <tr key={version.version_id}>
                    <th scope="row">
                      <code>{version.version_id}</code>
                    </th>
                    {/* Truncated: enough to compare two versions by eye, short enough to read.
                        `shortHash` returns "" for a digest that is not the contract's shape, so
                        a malformed hash shows blank rather than as a plausible one. */}
                    <td>
                      <code>{shortHash(version.content_hash)}</code>
                    </td>
                    <td className="nowrap">{formatDateTime(locale, version.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {/* Restore: stated, not stubbed. */}
        <div className="panel panel--sunken stack-tight">
          <h3>{t("editor.restore.title")}</h3>
          <p className="muted">{t("editor.restore.body")}</p>
        </div>
      </section>

      <section className="stack-tight" aria-labelledby="editor-diff-title">
        <div className="section-head">
          <h2 id="editor-diff-title">{t("editor.diff.title")}</h2>
        </div>

        {runId === null ? (
          // Not an error: the surface has to be told which run's report to work on, and it says
          // how rather than guessing one and presenting the guess as the document's state.
          <EmptyPanel title={t("editor.diff.noRun.title")} body={t("editor.diff.noRun.body")} />
        ) : report !== null && !report.ok ? (
          <ErrorPanel error={report.error} t={t} />
        ) : report !== null ? (
          <>
            {baselineId !== null && baseline !== null && !baseline.ok ? (
              // The baseline failed while the current report read fine: the diff still renders
              // against "no baseline", and the failure is disclosed rather than looking like a
              // report with no changes in it.
              <p className="note note--warn">{t("editor.diff.baselineUnreadable")}</p>
            ) : null}
            <PatchWorkbench
              current={report.data}
              baseline={baseline?.ok ? baseline.data : null}
              locale={locale}
            />
          </>
        ) : null}
      </section>
    </div>
  );
}
