import { i18n } from "@/lib/i18n";

export default async function PrivacyNoticePage() {
  const { t } = await i18n();
  return (
    <article className="stack prose policy">
      <div className="page-head">
        <p className="page-eyebrow">{t("app.footer.privacyNotice")}</p>
        <h1>{t("public.privacyNotice.title")}</h1>
      </div>
      <p className="notice">{t("public.privacyNotice.intro")}</p>

      <section className="policy-section stack-tight">
        <h2>{t("public.privacyNotice.purposes.title")}</h2>
        <p>{t("public.privacyNotice.purposes.body")}</p>
      </section>

      <section className="policy-section stack-tight">
        <h2>{t("public.privacyNotice.basis.title")}</h2>
        <p>{t("public.privacyNotice.basis.body")}</p>
      </section>

      <section className="policy-section stack-tight">
        <h2>{t("public.privacyNotice.rights.title")}</h2>
        <p>{t("public.privacyNotice.rights.body")}</p>
      </section>

      <section className="policy-section stack-tight">
        <h2>{t("public.privacyNotice.retention.title")}</h2>
        {/* Retention durations are policy data held by the API. There is no endpoint for them
            in api-v1.yaml yet, and a hardcoded duration here would be an unverified claim about
            how long data is kept, so the section states that instead of inventing a table. */}
        <p className="muted">{t("public.privacyNotice.retention.pending")}</p>
      </section>

      <section className="policy-section stack-tight">
        <h2>{t("public.privacyNotice.cookies.title")}</h2>
        <p>{t("public.privacyNotice.cookies.body")}</p>
      </section>
    </article>
  );
}
