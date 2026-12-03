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
