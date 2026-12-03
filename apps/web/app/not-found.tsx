import Link from "next/link";
import { i18n } from "@/lib/i18n";

export default async function NotFound() {
  const { t } = await i18n();
  return (
    <main id="main" className="app-main stack">
      <h1>{t("app.notFound.title")}</h1>
      <p className="muted">{t("app.notFound.body")}</p>
      <p>
        <Link href="/workspace">{t("app.nav.workspace")}</Link>
      </p>
    </main>
  );
}
