import { notFound } from "next/navigation";
import { ErrorPanel } from "@/components/Panels";
import { DecisionForm } from "@/components/review/DecisionForm";
import { ReportView } from "@/components/review/ReportView";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";
import type { Report, Run } from "@/lib/contracts";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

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

  // `baseline` is another run's report to compare against. It is validated as a uuid here, so
  // the value cannot be shaped into an upstream path.
  const rawBaseline = query["baseline"];
  const baselineId =
    typeof rawBaseline === "string" && UUID.test(rawBaseline) ? rawBaseline : null;

  const [run, report, baseline] = await Promise.all([
    read<Run>(session, `/runs/${encodeURIComponent(runId)}`),
    read<Report>(session, `/reports/${encodeURIComponent(runId)}`),
    baselineId === null
      ? Promise.resolve(null)
      : read<Report>(session, `/reports/${baselineId}`),
  ]);

  if (!report.ok) {
    if (report.error.status === 404) notFound();
    return (
      <ErrorPanel error={report.error} t={t} />
    );
  }

  return (
    <div className="review-page">
      <div className="page-head review-head motion-rise">
        <h1>{t("review.title")}</h1>
      </div>

      {run.ok && run.data.review_required ? (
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
          <DecisionForm
            runId={runId}
            locale={locale}
            canReview={viewer?.can.review === true}
          />
        }
      />
    </div>
  );
}
