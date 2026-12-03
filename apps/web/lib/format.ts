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

/**
 * A date with no time, for a value that carries none.
 *
 * `formatDateTime` adds `timeStyle: "short"`, so a date-only claim value like `2027-06-30`
 * rendered as "Jun 30, 2027, 1:00 AM" — a time the document never stated, invented by the
 * formatter and shifted by the host's offset into the bargain. A contract end date must not
 * acquire an hour on its way to the screen.
 *
 * Formatted in UTC deliberately: `Date` parses a bare `YYYY-MM-DD` as midnight UTC, and
 * rendering that in the host zone can move the date by a whole day.
 */
export function formatDateOnly(locale: Locale, iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(date);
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
