import type { Locale } from "./i18n/config";

// Intl is given an explicit locale on every call: a formatter that falls back to the host
// locale renders a French date on an Arabic page.
const DATE: Record<Locale, Intl.DateTimeFormatOptions> = {
  fr: { dateStyle: "medium", timeStyle: "short" },
  ar: { dateStyle: "medium", timeStyle: "short" },
  en: { dateStyle: "medium", timeStyle: "short" },
};

export function formatDateTime(locale: Locale, iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(locale, DATE[locale]).format(date);
}

export function formatInteger(locale: Locale, value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "";
  return new Intl.NumberFormat(locale).format(value);
}

export function formatPercent(locale: Locale, fraction: number): string {
  const clamped = Math.min(1, Math.max(0, fraction));
  return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }).format(clamped);
}

export function formatBytes(locale: Locale, bytes: number): string {
  const mib = bytes / (1024 * 1024);
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(mib);
}

/** A content hash is shown truncated: enough to compare two versions, short enough to read. */
export function shortHash(hash: string | null | undefined): string {
  if (typeof hash !== "string") return "";
  const digest = hash.startsWith("sha256:") ? hash.slice(7) : hash;
  return /^[0-9a-f]{64}$/.test(digest) ? digest.slice(0, 12) : "";
}
