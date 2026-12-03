import { i18n } from "@/lib/i18n";

export default async function AiDisclosurePage() {
  const { t } = await i18n();
  // The active provider is tenant configuration held by the API. Until a surface is authorised
  // to read it, the field reads "non vérifiée" rather than being omitted or guessed.
  const activeProvider = null;

  return (
    <article className="stack">
      <h1>{t("public.aiDisclosure.title")}</h1>
      <p>{t("public.aiDisclosure.body")}</p>

      <section className="panel stack-tight">
        <h2>{t("public.aiDisclosure.provider.title")}</h2>
        <p>{activeProvider ?? t("public.aiDisclosure.provider.unverified")}</p>
        <p className="notice">{t("public.aiDisclosure.noFallback")}</p>
      </section>
    </article>
  );
}
