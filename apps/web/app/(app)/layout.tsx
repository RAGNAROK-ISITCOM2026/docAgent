import type { ReactNode } from "react";
import Link from "next/link";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { AppNav } from "@/components/AppNav";
import { AgentDot } from "@/components/assistant/AgentDot";
import { BrandMark } from "@/components/BrandMark";
import { LocaleSwitch } from "@/components/LocaleSwitch";
import { ThemeSwitch } from "@/components/ThemeSwitch";
import { serverSession, serverViewer } from "@/lib/bff/server";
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
  // A request without trusted forwarded identity gets no shell. It goes to the landing page,
  // never to `/login`: reached directly, Tinyauth has no `redirect_uri` and strands the visitor
  // on its own `/logout` page. Only the edge's forward_auth can supply that parameter, and it
  // already does for anything arriving through the edge -- so this branch is the direct-to-Next
  // case, where `/login` is not even routable. The app still issues no credential.
  if (session === null) redirect("/");

  // Affordance only. A hidden link is a courtesy, never a control: the BFF and the API both
  // re-decide, and `/admin` itself renders a refusal rather than relying on this.
  const viewer = await serverViewer();

  const nav: {
    href: string;
    label: string;
    icon: "workspace" | "review" | "admin" | "privacy" | "evaluation";
  }[] = [
    { href: "/workspace", label: t("app.nav.workspace"), icon: "workspace" },
    { href: "/review", label: t("app.nav.review"), icon: "review" },
    // Ungated, unlike /admin: the Evaluation Dashboard reads `evaluation/baselines/*.md`, which
    // are this repository's own quality records. No tenant content, no document and no personal
    // data passes through it, so there is no affordance to withhold.
    { href: "/evaluation", label: t("app.nav.evaluation"), icon: "evaluation" },
    ...(viewer?.can.admin === true
      ? [{ href: "/admin", label: t("app.nav.admin"), icon: "admin" as const }]
      : []),
    { href: "/privacy", label: t("app.nav.privacy"), icon: "privacy" },
  ];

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

          {/* The account strip. Sign-out is a plain link to the edge, exactly as sign-in is a
              plain link to a protected route: the app issues no credential and so cannot
              revoke one. Only `edge-auth` can end the session, and routing through it keeps
              that the single place a session dies. The initial is derived from the id the
              edge forwarded; no email and no display name reaches this layout. */}
          <div className="rail-account">
            <span aria-hidden="true" className="rail-avatar">
              {session.userId.slice(0, 1).toUpperCase()}
            </span>
            <span className="rail-identity">
              <span className="rail-identity-name">{session.userId}</span>
              <span className="rail-identity-roles">{session.roles.join(", ")}</span>
            </span>
            <a
              className="rail-signout da-press da-hover"
              /* Edge-owned route, served by Tinyauth at the root of the public hostname -
                 see apps/edge-auth/nginx/snippets/tinyauth-public.conf. Not a BFF route: the
                 app issues no credential, so only the edge can end a session. */
              href="/logout"
              aria-label={t("app.account.signOut")}
              title={t("app.account.signOut")}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
                <path d="M16 17l5-5-5-5" />
                <path d="M21 12H9" />
              </svg>
            </a>
          </div>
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

      {/* The floating assistant, on every authenticated page. It receives affordance flags
          only — the same courtesy as the hidden Admin link — and acts through the BFF, where
          the API re-decides every request with this user's own permissions. */}
      <AgentDot
        locale={locale}
        can={{
          run: viewer?.can.run === true,
          export: viewer?.can.export === true,
          admin: viewer?.can.admin === true,
        }}
      />
    </div>
  );
}
