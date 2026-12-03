/**
 * The DocAgent logomark, inline.
 *
 * Inline rather than `public/brand/*.png` on purpose: the raster lockup is 107 kB for a 32 px
 * slot, it needs an image request and an optimizer in the deployment unit, and it cannot follow
 * the theme. This is 1 kB of markup, crisp at any size, and it inherits `currentColor` so the
 * glyph stays legible on the brand gradient in both themes.
 *
 * Decorative: the product name sits beside it as real text, so the mark is hidden from the
 * accessibility tree instead of repeating that name.
 */
export function BrandMark() {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
      {/* The page. */}
      <path
        d="M6.25 2.75h7.1L19.25 8.6v12.65a1 1 0 0 1-1 1H6.25a1 1 0 0 1-1-1V3.75a1 1 0 0 1 1-1Z"
        fill="currentColor"
        opacity="0.28"
      />
      {/* Its folded corner: the provenance of the page is part of the mark. */}
      <path
        d="M13.35 2.75V8.6h5.9"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinejoin="round"
      />
      {/* Two lines of extracted text and a check: read, then verified. */}
      <path
        d="M8.6 12.4h7.3M8.6 15.5h4.4"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      <path
        d="M9.1 18.9l1.7 1.7 3.4-3.6"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
