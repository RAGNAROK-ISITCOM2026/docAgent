import Link from "next/link";
import { notFound } from "next/navigation";
import { LocaleSwitch } from "@/components/LocaleSwitch";
import { serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";

/**
 * Authenticated shell. Identity is re-read from the request here and again in every route
 * handler; this layout renders chrome, it does not grant anything.
 */
export default async function AppLayout({ children }: { children: React.ReactNode }) {
  const { locale, t } = await i18n();
  const session = await serverSession();
  // A request without trusted forwarded identity gets no shell. edge-auth is what sends a
  // visitor to a login; the app does not improvise one.
  if (session === null) notFound();

  return (
    <div className="app-shell">
      <header className="app-header">
        <strong>{t("app.name")}</strong>
        <nav className="app-nav" aria-label={t("app.nav.label")}>
          <ul>
            <li>
              <Link href="/workspace">{t("app.nav.workspace")}</Link>
            </li>
            <li>
              <Link href="/privacy">{t("app.nav.privacy")}</Link>
            </li>
          </ul>
        </nav>
        <LocaleSwitch locale={locale} />
      </header>

      <main id="main" className="app-main stack">
        {/* An AI-produced result says so, on every authenticated surface. */}
        <p className="notice muted">{t("app.ai.disclosure")}</p>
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
