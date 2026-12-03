import type { ReactNode } from "react";
import type { Metadata, Viewport } from "next";
import { cookies } from "next/headers";
// One stylesheet from the in-app design system: tokens, base, components, rtl and print.
import "@/ds/styles/index.css";
import "./globals.css";
import { UiI18n } from "@/components/UiI18n";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";
import { DEFAULT_THEME, THEME_COOKIE, isTheme } from "@/lib/theme";

export const metadata: Metadata = {
  // The product name is the only literal here; it is a proper noun, not UI copy.
  title: "DocAgent",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
  // Served from apps/web/public, sourced from assets/. Same-origin only: the CSP allows no
  // third-party image host, so an external icon URL would simply fail to load.
  icons: {
    icon: [
      { url: "/favicon-32.png", sizes: "32x32", type: "image/png" },
      { url: "/favicon-16.png", sizes: "16x16", type: "image/png" },
    ],
    apple: [{ url: "/apple-touch-icon.png", sizes: "512x512", type: "image/png" }],
  },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  // `color-scheme` is not pinned here any more: it follows the chosen theme, which each
  // palette block in tokens.css declares for itself. Pinning it to light told the browser to
  // render native controls and scrollbars light even once the dark palette was in use.
};

/**
 * `lang` and `dir` come from the negotiated locale, never from a document. A document's own
 * language is applied per block, inside the surface.
 *
 * `data-theme` is resolved here, on the server, from the preference cookie - so the first
 * paint is already the chosen theme and there is no flash of the other one. The attribute is
 * what `ds/tokens/tokens.css` keys its two palettes on.
 */
export default async function RootLayout({ children }: { children: ReactNode }) {
  const { locale, t } = await i18n();
  const dir = directionOf(locale);
  const cookie = (await cookies()).get(THEME_COOKIE)?.value;
  const theme = isTheme(cookie) ? cookie : DEFAULT_THEME;

  return (
    <html lang={locale} dir={dir} data-theme={theme}>
      <body>
        <a className="skip-link" href="#main">
          {t("app.skipToContent")}
        </a>
        {/* The design system resolves its own labels from the catalog it declares. */}
        <UiI18n locale={locale} dir={dir}>
          {children}
        </UiI18n>
      </body>
    </html>
  );
}
