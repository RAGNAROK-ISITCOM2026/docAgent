import { i18n } from "@/lib/i18n";

/** A designed loading state, not an afterthought: it announces itself and reserves the layout
 *  so the surface does not jump when the data lands. The placeholder shapes are hidden from
 *  the accessibility tree, so a reader hears the status once rather than a list of empty boxes.
 *  `.dga-skeleton` stops moving under `prefers-reduced-motion` while still holding the space. */
export default async function Loading() {
  const { t } = await i18n();
  return (
    <div className="app-main stack" role="status" aria-live="polite">
      <span className="dga-visually-hidden">{t("app.loading")}</span>

      <div className="stack-tight" aria-hidden="true">
        <span className="dga-skeleton skeleton-title" />
        <span className="dga-skeleton skeleton-line skeleton-line--short" />
      </div>

      <div className="panel stack-tight" aria-hidden="true">
        <span className="dga-skeleton skeleton-line" />
        <span className="dga-skeleton skeleton-line" />
        <span className="dga-skeleton skeleton-line skeleton-line--short" />
      </div>

      <span className="dga-skeleton skeleton-block" aria-hidden="true" />
    </div>
  );
}
