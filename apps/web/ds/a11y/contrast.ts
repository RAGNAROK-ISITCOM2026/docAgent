/** WCAG 2.2 relative luminance and contrast ratio. Used by the contrast test,
 *  which is a merge gate: a token pair below its floor does not ship. */

export const CONTRAST_FLOOR = {
  /** 1.4.3 normal text. */
  bodyText: 4.5,
  /** 1.4.3 large text (>=18.66px bold or >=24px). */
  largeText: 3,
  /** 1.4.11 UI components and meaningful graphics, incl. the focus indicator. */
  uiComponent: 3,
} as const;

const channel = (value: number): number =>
  value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;

export function relativeLuminance(hex: string): number {
  const h = hex.replace("#", "");
  const full = h.length === 3 ? h.split("").map((c) => c + c).join("") : h;
  if (!/^[0-9a-fA-F]{6}$/.test(full)) throw new Error("expected a 3- or 6-digit hex colour");
  const [r, g, b] = [0, 2, 4].map((i) => channel(Number.parseInt(full.slice(i, i + 2), 16) / 255));
  return 0.2126 * (r ?? 0) + 0.7152 * (g ?? 0) + 0.0722 * (b ?? 0);
}

export function contrastRatio(a: string, b: string): number {
  const [la, lb] = [relativeLuminance(a), relativeLuminance(b)];
  const [hi, lo] = la > lb ? [la, lb] : [lb, la];
  return (hi + 0.05) / (lo + 0.05);
}
