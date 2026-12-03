// Locale is a presentation concern and is safe on the client. It carries no identifier.
export const LOCALES = ["fr", "ar", "en"] as const;
export type Locale = (typeof LOCALES)[number];
export const DEFAULT_LOCALE: Locale = "fr";

export const LOCALE_COOKIE = "docagent_locale";
/** Set by middleware from the negotiated locale. A client-sent value is overwritten. */
export const LOCALE_HEADER = "x-docagent-locale";

export const RTL_LOCALES: readonly Locale[] = ["ar"];

export function isLocale(value: string | null | undefined): value is Locale {
  return typeof value === "string" && (LOCALES as readonly string[]).includes(value);
}

export type Direction = "ltr" | "rtl";

export function directionOf(locale: Locale): Direction {
  return RTL_LOCALES.includes(locale) ? "rtl" : "ltr";
}

/**
 * Direction for one document block. A bilingual document keeps per-block direction, so the
 * block's own language wins over the interface locale. `auto` is refused on purpose: the
 * first strong character of untrusted text would decide the layout.
 */
export function directionOfLanguage(language: string | null | undefined): Direction {
  if (!language) return "ltr";
  const primary = language.toLowerCase().split(/[-_]/)[0] ?? "";
  return ["ar", "fa", "he", "ur", "ps", "syr", "dv"].includes(primary) ? "rtl" : "ltr";
}

/** Negotiates from Accept-Language without trusting its length or shape. */
export function negotiate(acceptLanguage: string | null): Locale {
  if (!acceptLanguage) return DEFAULT_LOCALE;
  const ranked = acceptLanguage
    .slice(0, 256)
    .split(",")
    .map((part) => {
      const [tag = "", ...params] = part.trim().split(";");
      const q = params.find((p) => p.trim().startsWith("q="));
      const weight = q ? Number.parseFloat(q.split("=")[1] ?? "0") : 1;
      return { tag: (tag.split("-")[0] ?? "").toLowerCase(), weight: Number.isFinite(weight) ? weight : 0 };
    })
    .sort((a, b) => b.weight - a.weight);

  for (const { tag } of ranked) {
    if (isLocale(tag)) return tag;
  }
  return DEFAULT_LOCALE;
}
