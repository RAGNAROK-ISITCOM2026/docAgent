import { notFound } from "next/navigation";
import { RunProgressPanel } from "@/components/runs/RunProgressPanel";
import { read, serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import type { Run } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export default async function RunPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();

  // Server-rendered first state, then the stream. A reload never loses a running job.
  const result = await read<Run>(session, `/runs/${encodeURIComponent(runId)}`);
  if (!result.ok) {
    if (result.error.status === 404) notFound();
    return (
      <section className="state-card state-card--error" role="alert">
        <h1 className="state-card__title">{t("app.error.title")}</h1>
        <p>{t(result.error.messageKey)}</p>
        <p className="subtle">
          {t("app.error.correlation")}: <code>{result.error.correlationId}</code>
        </p>
      </section>
    );
  }

  return <RunProgressPanel run={result.data} locale={locale} />;
}
