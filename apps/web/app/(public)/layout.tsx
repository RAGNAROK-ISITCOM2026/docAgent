import type { ReactNode } from "react";
import Link from "next/link";
import { BrandMark } from "@/components/BrandMark";
import { i18n } from "@/lib/i18n";

/**
 * Pre-login surfaces. No session read, no API call, no third-party resource and no tracker:
 * the privacy notice has to be reachable before anyone consents to anything.
 */
export default async function PublicLayout({ children }: { children: ReactNode }) {
  const { t } = await i18n();
  return (
    <div className="app-shell">
      <header className="app-header">
        <Link className="brand" href="/">
          <span className="brand-mark">
            <BrandMark />
          </span>
          <span className="brand-name">{t("app.name")}</span>
        </Link>
        <nav className="header-links" aria-label={t("app.nav.label")}>
          <ul>
            <li>
              <Link href="/privacy-notice">{t("app.footer.privacyNotice")}</Link>
            </li>
            <li>
              <Link href="/ai-disclosure">{t("app.footer.aiDisclosure")}</Link>
            </li>
          </ul>
        </nav>
      </header>

      <main id="main" className="app-main app-main--centred">{children}</main>
    </div>
  );
}
