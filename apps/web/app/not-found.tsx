import Link from "next/link";
import { i18n } from "@/lib/i18n";

export default async function NotFound() {
  const { t } = await i18n();
  return (
    <main id="main" className="app-main">
      <div className="state-card motion-rise">
        <p className="state-card__title">{t("app.notFound.title")}</p>
        <p className="muted">{t("app.notFound.body")}</p>
        <Link className="dga-button dga-button--primary" href="/workspace">
          {t("app.nav.workspace")}
        </Link>
      </div>
    </main>
  );
}
