import Link from "next/link";
import { notFound } from "next/navigation";
import { EmptyPanel, ErrorPanel } from "@/components/Panels";
import { ClaimGroupPanel, CoveragePanel } from "@/components/analysis/Claims";
import { SensitivityTag } from "@/components/ui";
import { read, serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";
import { CLAIM_GROUPS, auditCoverage, groupClaims, isClaim } from "@/lib/analysis/claims";
import type { Analysis, Document } from "@/lib/contracts";

/**
 * Analysis Center.
 *
 * What the analyser read out of one document: its claims, each marked `extracted`, `inferred` or
 * `missing`, each citing the page and block it came from, and the coverage counters reconciled
 * against one another.
 *
 * **The endpoint is not in `api-v1.yaml` yet.** I1 is building
 * `GET /documents/{document_id}/analysis`; `schemas/agents/analyzer.out.json` is published, so
 * this is built against that shape. A 404 renders a named disclosure rather than
 * `error.not_found`, because "no such endpoint" and "this document has no analysis" are
 * different facts.
 *
 * Two deliberate absences, each with a reason rather than a placeholder:
 *
 *  - **No "analyse this document" control.** `AnalyzerOutput` is produced by a run, and handoff
 *    I4-2 is explicit that the route reads a *recorded* analysis: `analyze` needs an
 *    `ExtractionPort` with no default and no fallback, and a synchronous analysis is a job on
 *    `agent.runs`. `apps/web` runs no long generations, so this page starts nothing.
 *  - **No sections panel.** Spec 12 lists "sections" for this surface, but sections live in
 *    `Report.sections`, which the review surface already renders with their
 *    supported/partial/unsupported status. Rendering them here from a different payload would be
 *    a second, unversioned account of the same thing.
 */
export const dynamic = "force-dynamic";

/** Opaque document id, per ADR 0019: shape and length only, nothing parsed out of it. */
const DOCUMENT_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

export default async function AnalysisPage({
  params,
}: {
  params: Promise<{ documentId: string }>;
}) {
  const { documentId } = await params;
  const { locale, t } = await i18n();
  const dir = directionOf(locale);
  const session = await serverSession();
  if (session === null) notFound();
  if (!DOCUMENT_ID.test(documentId)) notFound();

  const [document, analysis] = await Promise.all([
    read<Document>(session, `/documents/${encodeURIComponent(documentId)}`),
    read<Analysis>(session, `/documents/${encodeURIComponent(documentId)}/analysis`),
  ]);

  const head = (
    <div className="page-head motion-rise">
      <p className="page-eyebrow">
        <Link className="ref-link" href={`/workspace/${encodeURIComponent(documentId)}`}>
          {t("analysis.backToDocument")}
        </Link>
      </p>
      <h1>{t("analysis.title")}</h1>
      <p className="page-lead">{t("analysis.lead")}</p>
      {document.ok ? (
        <div className="meta-row">
          <span className="meta-item">
            <span className="meta-label">{t("analysis.document.state")}</span>
            <span className="meta-value state-text" data-state={document.data.state}>
              {t(`document.state.${document.data.state}`)}
            </span>
          </span>
          <span className="meta-item">
            <span className="meta-label">{t("analysis.document.sensitivity")}</span>
            <span className="meta-value">
              <SensitivityTag sensitivity={document.data.sensitivity} />
            </span>
          </span>
        </div>
      ) : null}
    </div>
  );

  if (!analysis.ok) {
    // `GET /documents/{document_id}/analysis` is declared and served now, so a 404 no longer
    // means "the endpoint does not exist" — it means no run has analysed this document yet.
    // Those are different facts; the surface was right to distinguish them while only the first
    // was true, and saying it now would be wrong in the same way, in the other direction.
    const notAnalysed = analysis.error.status === 404;
    return (
      <div className="stack">
        {head}
        {notAnalysed ? (
          <div className="gap stack-tight">
            <div className="section-head">
              <h3>{t("analysis.none.title")}</h3>
            </div>
            <p>{t("analysis.none.body")}</p>
            <p className="muted">{t("analysis.none.built")}</p>
          </div>
        ) : (
          <ErrorPanel error={analysis.error} t={t} />
        )}
      </div>
    );
  }

  // Shape-checked at the boundary. A claim without at least one citation fails `isClaim`, which
  // is the schema's own `minItems: 1`, and the count of rejected items is disclosed below: an
  // uncited value rendered beside cited ones is the one thing this surface must never do.
  const raw = Array.isArray(analysis.data?.claims) ? analysis.data.claims : [];
  const claims = raw.filter(isClaim);
  const rejected = raw.length - claims.length;

  const grouped = groupClaims(claims);
  const coverage = auditCoverage(analysis.data?.coverage);
  const language = typeof analysis.data?.language === "string" ? analysis.data.language : null;

  return (
    <div className="stack">
      {head}

      <CoveragePanel coverage={coverage} language={language} claimCount={claims.length} t={t} />

      {rejected > 0 ? (
        <p className="note note--warn">{t("analysis.rejected", { count: String(rejected) })}</p>
      ) : null}

      {claims.length === 0 ? (
        <EmptyPanel title={t("analysis.claims.none.title")} body={t("analysis.claims.none.body")} />
      ) : (
        // `missing` first, by `CLAIM_GROUPS` order: a field the analyser looked for and did not
        // find is what a reader is most likely to miss, so it does not go at the bottom.
        CLAIM_GROUPS.map((group) => {
          const rows = grouped.get(group) ?? [];
          if (rows.length === 0) return null;
          return (
            <ClaimGroupPanel
              key={group}
              group={group}
              claims={rows}
              locale={locale}
              dir={dir}
              t={t}
            />
          );
        })
      )}

      <div className="panel panel--sunken stack-tight">
        <h2>{t("analysis.sections.title")}</h2>
        <p className="muted">{t("analysis.sections.body")}</p>
      </div>
    </div>
  );
}
