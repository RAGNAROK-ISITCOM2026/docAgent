import { notFound } from "next/navigation";
import Link from "next/link";
import { QuarantineBanner } from "@/components/ui";
import { ErrorPanel } from "@/components/Panels";
import { StartRun } from "@/components/workspace/StartRun";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { formatDateTime, formatInteger, shortHash } from "@/lib/format";
import type { Document, DocumentVersion } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export default async function DocumentPage({
  params,
}: {
  params: Promise<{ documentId: string }>;
}) {
  const { documentId } = await params;
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  const viewer = await serverViewer();

  const path = `/documents/${encodeURIComponent(documentId)}`;
  const [document, versions] = await Promise.all([
    read<Document>(session, path),
    read<DocumentVersion[]>(session, `${path}/versions`),
  ]);

  if (!document.ok) {
    // 404 covers absent and not-readable alike; the surface does not try to tell them apart.
    if (document.error.status === 404) notFound();
    return (
      <ErrorPanel error={document.error} t={t} />
    );
  }

  const data = document.data;
  const quarantined = data.state === "quarantined" || data.state === "scanning";

  return (
    <div className="stack">
      {/* The reference is the content hash, never the filename. */}
      <h1>
        <code>{shortHash(data.content_hash)}</code>
      </h1>

      <section className="panel stack-tight">
        <p className="row">
          <span>{t(`document.state.${data.state}`)}</span>
          <span>{t(`workspace.upload.sensitivity.${data.sensitivity}`)}</span>
          <span className="muted">
            {t("workspace.list.column.pages")} {formatInteger(locale, data.page_count ?? null)}
          </span>
          <span className="muted">{formatDateTime(locale, data.created_at)}</span>
        </p>
        <p>
          {data.rag_enabled
            ? t("workspace.list.rag.enabled")
            : t("workspace.list.rag.disabled")}
        </p>
        {data.needs_review ? <p className="notice">{t("workspace.list.needsReview")}</p> : null}
        {/* A quarantined document offers no action at all: fail closed, visibly. */}
        {quarantined ? (
          <QuarantineBanner
            reason={data.state === "scanning" ? "scan_pending" : "scanner_unavailable"}
            document={{ document_id: data.document_id, version_id: data.content_hash }}
          />
        ) : null}
      </section>

      {viewer?.can.run && !quarantined ? (
        <section className="panel stack" aria-labelledby="run-actions">
          <h2 id="run-actions">{t("workspace.run.title")}</h2>
          <StartRun
            documentId={documentId}
            locale={locale}
            kind="ocr"
            labelKey="workspace.run.ocr"
          />
          <StartRun
            documentId={documentId}
            locale={locale}
            kind="agent"
            labelKey="workspace.run.agent"
          />
        </section>
      ) : null}

      <section className="stack" aria-labelledby="versions-title">
        <h2 id="versions-title">{t("workspace.versions.title")}</h2>
        {versions.ok && (versions.data ?? []).length > 0 ? (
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
        ) : (
          <p className="muted">{t("workspace.versions.empty")}</p>
        )}
      </section>

      <p>
        <Link href="/workspace">{t("app.nav.workspace")}</Link>
      </p>
    </div>
  );
}
