import type { Metadata, Viewport } from "next";
// One stylesheet from the design system: tokens, base, components, rtl.css and print.css.
import "@docagent/ui/styles.css";
import "./globals.css";
import { UiI18n } from "@/components/UiI18n";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";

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
  colorScheme: "light",
};

/**
 * `lang` and `dir` come from the negotiated locale, never from a document. A document's own
 * language is applied per block, inside the surface.
 */
export default async function RootLayout({ children }: { children: React.ReactNode }) {
  const { locale, t } = await i18n();
  const dir = directionOf(locale);

  return (
    <html lang={locale} dir={dir}>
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
