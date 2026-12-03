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
    <div className="privacy-page">
      <div className="page-head privacy-head motion-rise">
        <h1 className="privacy-head__title">{t("privacy.title")}</h1>
        {/* It orients rather than warns, so it reads as the page's lead. */}
        <p className="page-lead privacy-head__lead">{t("privacy.intro")}</p>
      </div>

      <div className="privacy-layout">
        <section
          className="privacy-main motion-rise"
          style={{ "--i": 1 } as React.CSSProperties}
          aria-labelledby="requests-title"
        >
          <div className="section-head privacy-main__head">
            <h2 id="requests-title">{t("privacy.list.title")}</h2>
            {result.ok ? (
              <span className="privacy-mono">{String((result.data ?? []).length)}</span>
            ) : null}
          </div>
          {result.ok ? (
            <RightsRequestList requests={result.data ?? []} locale={locale} t={t} />
          ) : (
            <ErrorPanel error={result.error} t={t} />
          )}
        </section>

        <aside
          className="privacy-side motion-rise"
          style={{ "--i": 2 } as React.CSSProperties}
          aria-labelledby="rights-title"
        >
          <RightsRequestForm locale={locale} />
        </aside>
      </div>
    </div>
  );
}
