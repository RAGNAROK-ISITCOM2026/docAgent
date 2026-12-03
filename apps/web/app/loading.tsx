import { i18n } from "@/lib/i18n";

/** A designed loading state, not an afterthought: it announces itself and reserves the layout
 *  so the surface does not jump when the data lands. */
export default async function Loading() {
  const { t } = await i18n();
  return (
    <p className="app-main muted" role="status" aria-live="polite">
      {t("app.loading")}
    </p>
  );
}
