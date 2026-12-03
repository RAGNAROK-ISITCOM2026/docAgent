import type { ReactNode } from "react";
import Link from "next/link";
import { cookies } from "next/headers";
import { BrandMark } from "@/components/BrandMark";
import { LocaleSwitch } from "@/components/LocaleSwitch";
import { ThemeSwitch } from "@/components/ThemeSwitch";
import { i18n } from "@/lib/i18n";
import { DEFAULT_THEME, THEME_COOKIE, isTheme } from "@/lib/theme";

/**
 * Pre-login surfaces. No session read, no API call, no third-party resource and no tracker:
 * the privacy notice has to be reachable before anyone consents to anything.
 *
 * The theme cookie is read here only to preselect the switch. It is a presentation preference
 * that carries no identifier, the same cookie the root layout already reads.
 */
export default async function PublicLayout({ children }: { children: ReactNode }) {
  const { locale, t } = await i18n();
  const cookie = (await cookies()).get(THEME_COOKIE)?.value;
  const theme = isTheme(cookie) ? cookie : DEFAULT_THEME;

  return (
    <div className="app-shell app-shell--public">
      <header className="app-header app-header--public">
        <Link className="brand" href="/">
          <span className="brand-mark">
            <BrandMark />
          </span>
          <span className="brand-name">{t("app.name")}</span>
        </Link>
        <nav className="header-links public-nav" aria-label={t("app.nav.label")}>
          <ul>
            <li>
              <Link href="/privacy-notice">{t("app.footer.privacyNotice")}</Link>
            </li>
            <li>
              <Link href="/ai-disclosure">{t("app.footer.aiDisclosure")}</Link>
            </li>
          </ul>
        </nav>
        <div className="public-actions">
          <div className="header-tools">
            <ThemeSwitch theme={theme} locale={locale} />
            <LocaleSwitch locale={locale} />
          </div>
          {/* A protected route, not `/login`: Tinyauth only receives a `redirect_uri` when the
              edge's forward_auth builds the 302. Linking `/login` directly reaches it bare, and
              it then sends the visitor to `/continue?redirect_uri=` and on to its own `/logout`
              page -- signed in, but stranded. The app still issues no credential. */}
          <Link className="public-signin press" href="/workspace">
            {t("home.nav.signIn")}
          </Link>
          <Link className="dga-button dga-button--primary" href="/workspace">
            {t("home.hero.cta")}
          </Link>
        </div>
      </header>

      <main id="main" className="app-main app-main--centred">{children}</main>

      <footer className="public-footer no-print">
        <span className="public-footer-brand">
          <span className="brand-mark brand-mark--small" aria-hidden="true" />
          {t("app.name")}
        </span>
        <nav aria-label={t("home.footer.label")}>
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
