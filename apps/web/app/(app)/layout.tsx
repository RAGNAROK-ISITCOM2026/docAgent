import type { ReactNode } from "react";
import Link from "next/link";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { AppNav } from "@/components/AppNav";
import { BrandMark } from "@/components/BrandMark";
import { LocaleSwitch } from "@/components/LocaleSwitch";
import { ThemeSwitch } from "@/components/ThemeSwitch";
import { serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { DEFAULT_THEME, THEME_COOKIE, isTheme } from "@/lib/theme";

/**
 * Authenticated shell: a workbench, so destinations stand in a rail beside the work rather
 * than as tabs above it. Identity is re-read from the request here and again in every route
 * handler; this layout renders chrome, it does not grant anything.
 */
export default async function AppLayout({ children }: { children: ReactNode }) {
  const { locale, t } = await i18n();
  const cookie = (await cookies()).get(THEME_COOKIE)?.value;
  const theme = isTheme(cookie) ? cookie : DEFAULT_THEME;
  const session = await serverSession();
  // A request without trusted forwarded identity gets no shell. `/login` is edge-auth's own
  // route (Tinyauth, behind Caddy's forward_auth), so this points at the existing login rather
  // than improvising one: the app still issues no credential and grants nothing.
  if (session === null) redirect("/login");

  const nav = [
    { href: "/workspace", label: t("app.nav.workspace"), icon: "workspace" },
    { href: "/privacy", label: t("app.nav.privacy"), icon: "privacy" },
  ] as const;

  return (
    <div className="app-shell app-shell--workbench">
      <div className="rail">
        <Link className="brand" href="/workspace">
          <span className="brand-mark">
            <BrandMark />
          </span>
          <span className="brand-name">{t("app.name")}</span>
        </Link>
        <AppNav label={t("app.nav.label")} items={nav} />
        <div className="rail-foot">
          {/* An AI-produced result says so, on every authenticated surface: the rail is the
              one piece of chrome every one of them shares. */}
          <p className="rail-disclosure">{t("app.ai.disclosure")}</p>
          <ul>
            <li>
              <Link href="/privacy-notice">{t("app.footer.privacyNotice")}</Link>
            </li>
            <li>
              <Link href="/ai-disclosure">{t("app.footer.aiDisclosure")}</Link>
            </li>
          </ul>
        </div>
      </div>

      <div className="app-body">
        <header className="app-header">
          {/* Presentation preferences, grouped: both write a cookie and re-render, neither
              carries an identifier, and both stay out of print. */}
          <div className="header-tools">
            <ThemeSwitch theme={theme} locale={locale} />
            <LocaleSwitch locale={locale} />
          </div>
        </header>

        <main id="main" className="app-main">
          {children}
        </main>
      </div>
    </div>
  );
}
