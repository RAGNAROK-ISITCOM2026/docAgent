"use client";

import { useMemo, type ReactNode } from "react";
import { I18nProvider, uiMessageKeys } from "@/components/ui";
import { translator } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";

/** Every `ui.*` key the design system declares, flattened from its own catalogue. */
function uiKeys(): readonly string[] {
  const out: string[] = [];
  for (const group of Object.values(uiMessageKeys)) {
    for (const key of Object.values(group as Record<string, string>)) out.push(key);
  }
  return out;
}

/**
 * Feeds `packages/ui` the messages for the keys it declares. The package holds no catalog of
 * its own, so this is where its labels become French or Arabic; `tests/i18n.test.ts` asserts
 * both bundles cover every key it asks for.
 */
export function UiI18n({
  locale,
  dir,
  children,
}: {
  locale: Locale;
  dir: Direction;
  children: ReactNode;
}) {
  const messages = useMemo(() => {
    const t = translator(locale);
    const map: Record<string, string> = {};
    for (const key of uiKeys()) map[key] = t(key);
    return map;
  }, [locale]);

  // `dir` is passed explicitly: it was resolved server-side from the negotiated locale, so the
  // package must not re-derive it and risk disagreeing with <html dir>.
  return (
    <I18nProvider locale={locale} dir={dir} messages={messages}>
      {children}
    </I18nProvider>
  );
}
