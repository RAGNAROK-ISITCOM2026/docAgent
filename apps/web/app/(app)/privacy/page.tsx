import { notFound } from "next/navigation";
import { ErrorPanel } from "@/components/Panels";
import { RightsRequestForm } from "@/components/privacy/RightsRequestForm";
import { RightsRequestList } from "@/components/privacy/RightsRequestList";
import { read, serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import type { RightsRequestState } from "@/lib/contracts";

export const dynamic = "force-dynamic";

export default async function PrivacyCenterPage() {
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();

  const result = await read<RightsRequestState[]>(session, "/privacy/rights-requests");

  return (
    <div className="stack">
      <div className="page-head">
        <p className="page-eyebrow">{t("app.nav.privacy")}</p>
        <h1>{t("privacy.title")}</h1>
        {/* It orients rather than warns, so it reads as the page's lead. */}
        <p className="page-lead">{t("privacy.intro")}</p>
      </div>

      <RightsRequestForm locale={locale} />

      <section className="stack-tight" aria-labelledby="requests-title">
        <div className="section-head">
          <h2 id="requests-title">{t("privacy.list.title")}</h2>
        </div>
        {result.ok ? (
          <RightsRequestList requests={result.data ?? []} locale={locale} t={t} />
        ) : (
          <ErrorPanel error={result.error} t={t} />
        )}
      </section>
    </div>
  );
}
