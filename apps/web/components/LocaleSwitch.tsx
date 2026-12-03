"use client";

import { useTransition } from "react";
import { useRouter } from "next/navigation";
import { LOCALE_COOKIE, LOCALES, isLocale, type Locale } from "@/lib/i18n/config";
import { translator } from "@/lib/i18n/client";

/**
 * Switching locale rewrites the cookie and re-renders. It does not change the URL: the locale
 * is a presentation choice, and a document's address must not depend on it.
 */
export function LocaleSwitch({ locale }: { locale: Locale }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const t = translator(locale);

  const change = (next: string) => {
    if (!isLocale(next) || next === locale) return;
    // Not HttpOnly on purpose: it is a UI preference, it carries no identifier, and the
    // switch has to work without a round trip. `max-age` is a year; `SameSite=Lax`.
    document.cookie = `${LOCALE_COOKIE}=${next}; path=/; max-age=31536000; samesite=lax`;
    startTransition(() => router.refresh());
  };

  return (
    <div className="locale-switch no-print">
      {/* The label is the control's name for a screen reader; on a narrow header the
          select carries it visually, so the text is not repeated beside it. */}
      <label className="dga-visually-hidden" htmlFor="locale-switch">
        {t("app.locale.label")}
      </label>
      <svg
        className="header-tool-icon"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
      >
        <circle cx="12" cy="12" r="9" />
        <path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z" />
      </svg>
      <select
        id="locale-switch"
        className="dga-control"
        name="locale"
        defaultValue={locale}
        disabled={pending}
        onChange={(event) => change(event.currentTarget.value)}
      >
        {LOCALES.map((value) => (
          <option key={value} value={value}>
            {t(`app.locale.${value}`)}
          </option>
        ))}
      </select>
    </div>
  );
}
