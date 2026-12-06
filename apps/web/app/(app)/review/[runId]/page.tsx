import Link from "next/link";
import { notFound } from "next/navigation";
import { ErrorPanel } from "@/components/Panels";
import { DecisionForm } from "@/components/review/DecisionForm";
import { ExportForm } from "@/components/review/ExportForm";
import { ReportView } from "@/components/review/ReportView";
import { read, readWorkingReport, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";
import type { Report, Run } from "@/lib/contracts";

export const dynamic = "force-dynamic";

// Opaque run id, per ADR 0019; still validated, so the value cannot be shaped into a path.
const RUN_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

export default async function ReviewPage({
  params,
  searchParams,
}: {
  params: Promise<{ runId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { runId } = await params;
  const query = await searchParams;
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  const viewer = await serverViewer();

  // `baseline` is another run's report to compare against. It is validated here, so the value
  // cannot be shaped into an upstream path.
  const rawBaseline = query["baseline"];
  const baselineId =
    typeof rawBaseline === "string" && RUN_ID.test(rawBaseline) ? rawBaseline : null;
  // `export` is the export job the form queued (it writes it into the URL), so a reload keeps
  // following it. Validated the same way; the BFF re-validates it before any upstream call.
  const rawExport = query["export"];
  const exportId = typeof rawExport === "string" && RUN_ID.test(rawExport) ? rawExport : null;

  const [run, report, baseline] = await Promise.all([
    read<Run>(session, `/runs/${encodeURIComponent(runId)}`),
    // The working copy while the decision is pending: this page is where it gets made.
    readWorkingReport(session, runId),
    baselineId === null
      ? Promise.resolve(null)
      : read<Report>(session, `/reports/${baselineId}`),
  ]);

  // A missing REPORT is not a missing PAGE. `notFound()` here turned every run that had not yet
  // produced a report into "Page introuvable", which is wrong twice over: the run exists and
  // answers 200, and the reason there is no report is that no agent has run — a fact the
  // reviewer needs told, not hidden behind a 404.
  //
  // The RUN is what decides whether this address is real, so only its absence is a 404.
  if (!run.ok) {
    if (run.error.status === 404) notFound();
    return <ErrorPanel error={run.error} t={t} />;
  }
  if (!report.ok && report.error.status !== 404) {
    return <ErrorPanel error={report.error} t={t} />;
  }
  if (!report.ok) {
    // The run, with no report yet. The state comes from the run rather than being guessed, so a
    // run still queued, one awaiting a human and one that failed each read differently.
    return (
      <div className="review-page">
        <div className="page-head review-head motion-rise">
          <h1>{t("review.title")}</h1>
        </div>
        <section className="panel stack">
          <h2>{t(`run.state.${run.data.state}`)}</h2>
          <p className="muted">{t("review.report.pending")}</p>
          <p>
            <Link
              className="dga-button dga-button--ghost press"
              href={`/runs/${encodeURIComponent(runId)}`}
            >
              {t("review.open.run")}
            </Link>
          </p>
        </section>
      </div>
    );
  }

  return (
    <div className="review-page">
      <div className="page-head review-head motion-rise">
        <h1>{t("review.title")}</h1>
        {/* The Audit Center is this same run seen from the auditor's side: typed findings with
            their evidence, rather than the report's prose. Run-scoped, so the id carries over
            unchanged and nothing is parsed out of it. */}
        <p className="page-actions">
          <Link
            className="dga-button dga-button--ghost press"
            href={`/audit/${encodeURIComponent(runId)}`}
          >
            {t("audit.open")}
          </Link>
        </p>
      </div>

      {run.ok && (run.data.review_required || run.data.state === "awaiting_review") ? (
        <p className="review-policy motion-fade">
          <svg viewBox="0 0 16 16" aria-hidden="true" className="review-glyph">
            <path
              d="M8 1.75l5.25 2v4c0 3.1-2.2 5.4-5.25 6.5C4.95 13.15 2.75 10.85 2.75 7.75v-4z"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinejoin="round"
            />
          </svg>
          {t("run.reviewRequired")}
        </p>
      ) : null}

      <ReportView
        report={report.data}
        baseline={baseline?.ok ? baseline.data : null}
        locale={locale}
        dir={directionOf(locale)}
        rail={
          <>
            <DecisionForm
              runId={runId}
              locale={locale}
              canReview={viewer?.can.review === true}
            />
            {/* Export sits after the decision: the API refuses one until the result is
                reviewed, so offering it first would offer an action that cannot succeed. */}
            <ExportForm
              runId={runId}
              locale={locale}
              canExport={viewer?.can.export === true}
              initialExportId={exportId}
            />
          </>
        }
      />
    </div>
  );
}
