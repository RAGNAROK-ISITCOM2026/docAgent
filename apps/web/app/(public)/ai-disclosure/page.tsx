import { i18n } from "@/lib/i18n";

export default async function AiDisclosurePage() {
  const { t } = await i18n();
  // The active provider is tenant configuration held by the API. Until a surface is authorised
  // to read it, the field reads "non vérifiée" rather than being omitted or guessed.
  const activeProvider = null;

  return (
    <article className="stack prose policy">
      <div className="page-head">
        <p className="page-eyebrow">{t("app.footer.aiDisclosure")}</p>
        <h1>{t("public.aiDisclosure.title")}</h1>
      </div>
      <p>{t("public.aiDisclosure.body")}</p>

      <section className="policy-section stack-tight">
        <h2>{t("public.aiDisclosure.provider.title")}</h2>
        <dl className="meta-row">
          <div className="meta-item">
            <dt className="meta-label">{t("public.aiDisclosure.provider.title")}</dt>
            <dd className="meta-value">
              {activeProvider ?? t("public.aiDisclosure.provider.unverified")}
            </dd>
          </div>
        </dl>
        <p className="notice">{t("public.aiDisclosure.noFallback")}</p>
      </section>
    </article>
  );
}
