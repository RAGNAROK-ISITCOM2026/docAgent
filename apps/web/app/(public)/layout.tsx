import Link from "next/link";
import { i18n } from "@/lib/i18n";

/**
 * Pre-login surfaces. No session read, no API call, no third-party resource and no tracker:
 * the privacy notice has to be reachable before anyone consents to anything.
 */
export default async function PublicLayout({ children }: { children: React.ReactNode }) {
  const { t } = await i18n();
  return (
    <div className="app-shell">
      <header className="app-header">
        <strong>{t("app.name")}</strong>
      </header>
      <main id="main" className="app-main stack">
        {children}
      </main>
      <footer className="app-footer">
        <nav aria-label={t("app.nav.label")}>
          <ul>
            <li>
              <Link href="/privacy-notice">{t("app.footer.privacyNotice")}</Link>
            </li>
            <li>
              <Link href="/ai-disclosure">{t("app.footer.aiDisclosure")}</Link>
            </li>
          </ul>
        </nav>
      </footer>
    </div>
  );
}
