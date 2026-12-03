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
    <div className="stack">
      <div className="page-head">
        <h1>{t("review.title")}</h1>
      </div>

      {run.ok && run.data.review_required ? (
        <p className="notice">{t("run.reviewRequired")}</p>
      ) : null}

      <ReportView
        report={report.data}
        baseline={baseline?.ok ? baseline.data : null}
        locale={locale}
        dir={directionOf(locale)}
      />

      <DecisionForm
        runId={runId}
        locale={locale}
        canReview={viewer?.can.review === true}
      />
    </div>
  );
}
