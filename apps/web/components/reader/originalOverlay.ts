import type { DocumentTextPage } from "@/lib/contracts";

/**
 * The pure half of the original-PDF viewer: how a block's `bbox` becomes a box on a rendered
 * page, which legend entry a block `kind` belongs to, and the limits that keep pdf.js inside a
 * sane memory budget. No DOM, no pdf.js — so every rule is testable on its own.
 *
 * `bbox` (api-v1.yaml 1.8.0, `BlockBox`) is in fractions of the page width/height, 0 = left/top,
 * in the stored page frame. It is document-derived, so it is validated here before it can
 * position anything: a non-number, an inverted box or one far outside the page is dropped, and
 * a box slightly past an edge (rounding in the extractor) is clamped to the page.
 */

export type BlockType = DocumentTextPage["blocks"][number];

/** The legend, in display order. Every block lands in exactly one entry; unknown → `other`. */
export const LEGEND_KINDS = [
  "text",
  "heading",
  "table",
  "figure",
  "signature",
  "stamp",
  "handwriting",
  "other",
] as const;

export type LegendKind = (typeof LEGEND_KINDS)[number];

const KIND_ALIASES: Record<string, LegendKind> = {
  text: "text",
  paragraph: "text",
  list: "text",
  list_item: "text",
  line: "text",
  caption: "text",
  footnote: "text",
  header: "text",
  footer: "text",
  page_header: "text",
  page_footer: "text",
  heading: "heading",
  title: "heading",
  section_header: "heading",
  subtitle: "heading",
  table: "table",
  figure: "figure",
  image: "figure",
  picture: "figure",
  chart: "figure",
  signature: "signature",
  stamp: "stamp",
  seal: "stamp",
  handwriting: "handwriting",
  handwritten: "handwriting",
};

/** `DocumentTextBlock.kind` is a free string (max 32); this folds it onto the legend. */
export function legendKindOf(kind: unknown): LegendKind {
  if (typeof kind !== "string") return "other";
  return KIND_ALIASES[kind.trim().toLowerCase()] ?? "other";
}

/** A box in CSS pixels, relative to the page's top-left corner. */
export type PixelRect = {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
};

/** How far past an edge a coordinate may be before the whole box is treated as garbage. */
const EDGE_TOLERANCE = 0.02;

function coordinate(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  if (value < -EDGE_TOLERANCE || value > 1 + EDGE_TOLERANCE) return null;
  return Math.min(1, Math.max(0, value));
}

/**
 * `bbox` fractions → a pixel box on a page drawn `pageWidth` × `pageHeight` CSS pixels.
 * `null` for an absent, malformed, out-of-range or empty box — never a box at the origin.
 */
export function overlayRect(bbox: unknown, pageWidth: number, pageHeight: number): PixelRect | null {
  if (typeof bbox !== "object" || bbox === null) return null;
  if (!(pageWidth > 0) || !(pageHeight > 0)) return null;
  const box = bbox as Record<string, unknown>;
  const x0 = coordinate(box["x0"]);
  const y0 = coordinate(box["y0"]);
  const x1 = coordinate(box["x1"]);
  const y1 = coordinate(box["y1"]);
  if (x0 === null || y0 === null || x1 === null || y1 === null) return null;
  if (x1 <= x0 || y1 <= y0) return null;
  return {
    left: x0 * pageWidth,
    top: y0 * pageHeight,
    width: (x1 - x0) * pageWidth,
    height: (y1 - y0) * pageHeight,
  };
}

/** Confidence as a whole percentage, or `null` when the extractor gave none (or nonsense). */
export function confidencePercent(confidence: unknown): number | null {
  if (typeof confidence !== "number" || !Number.isFinite(confidence)) return null;
  if (confidence < 0 || confidence > 1) return null;
  return Math.round(confidence * 100);
}

/** A block that can be drawn: its legend kind and its box in page fractions (unit page). */
export type PositionedBlock = {
  readonly block: BlockType;
  readonly kind: LegendKind;
  readonly unit: PixelRect;
};

/**
 * The page's drawable blocks, in reading order (`reading_index`, then the order the IR lists
 * them). This order is the DOM order of the boxes, so Tab walks them as a reader would.
 */
export function positionedBlocks(page: DocumentTextPage | undefined): readonly PositionedBlock[] {
  if (page === undefined) return [];
  const drawable: { item: PositionedBlock; order: number; index: number }[] = [];
  page.blocks.forEach((block, index) => {
    const unit = overlayRect(block.bbox, 1, 1);
    if (unit === null) return;
    const reading = block.reading_index;
    drawable.push({
      item: { block, kind: legendKindOf(block.kind), unit },
      order: typeof reading === "number" && Number.isInteger(reading) && reading >= 0 ? reading : Number.MAX_SAFE_INTEGER,
      index,
    });
  });
  return drawable
    .sort((a, b) => a.order - b.order || a.index - b.index)
    .map((entry) => entry.item);
}

/** The unit-page rect scaled to a page drawn at `width` × `height` CSS pixels. */
export function scaleRect(unit: PixelRect, width: number, height: number): PixelRect {
  return {
    left: unit.left * width,
    top: unit.top * height,
    width: unit.width * width,
    height: unit.height * height,
  };
}

// ------------------------------------------------------------------ memory and zoom limits

/** Pages beyond this are not rendered; the viewer says so and the text view has them all. */
export const MAX_RENDERED_PAGES = 300;
/** The largest PDF the viewer will load into memory (the BFF streams; the browser holds it). */
export const MAX_PDF_BYTES = 60 * 1024 * 1024;
/** One canvas never exceeds this many device pixels (≈ 4096 × 4096). */
export const MAX_CANVAS_PIXELS = 16_777_216;
export const MIN_ZOOM = 0.5;
export const MAX_ZOOM = 3;
export const ZOOM_STEP = 0.25;

/**
 * The backing-store scale for a page drawn `cssWidth` × `cssHeight`: the device pixel ratio
 * (crisp on a high-density screen), capped so the canvas stays under `MAX_CANVAS_PIXELS`.
 */
export function canvasScale(cssWidth: number, cssHeight: number, devicePixelRatio: number): number {
  const ratio = Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? Math.min(devicePixelRatio, 3) : 1;
  const area = cssWidth * cssHeight;
  if (!(area > 0)) return 1;
  const cap = Math.sqrt(MAX_CANVAS_PIXELS / area);
  return Math.max(0.25, Math.min(ratio, cap));
}

export function clampZoom(zoom: number): number {
  if (!Number.isFinite(zoom)) return 1;
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, Math.round(zoom * 100) / 100));
}

/** "Fit width": the zoom at which a page `pageWidth` points wide fills `containerWidth` px. */
export function fitWidthZoom(containerWidth: number, pageWidth: number): number {
  if (!(containerWidth > 0) || !(pageWidth > 0)) return 1;
  return clampZoom(containerWidth / pageWidth);
}

// ------------------------------------------------------------------ pdf.js, locked down

/**
 * The only options the viewer passes to `getDocument`, besides the bytes. Each closes a way for
 * the PDF to do more than be drawn:
 *
 *  - `isEvalSupported: false` — pdf.js never compiles PDF functions with `new Function` (and the
 *    CSP has no `unsafe-eval` in production anyway).
 *  - `enableXfa: false` — no XFA forms.
 *  - `useWasm: false` — no WebAssembly fetched or compiled (the CSP admits no `wasm-unsafe-eval`).
 *  - No `cMapUrl`, `standardFontDataUrl`, `iccUrl` or `wasmUrl`, and range/stream/auto-fetch off:
 *    the PDF is handed over as bytes and nothing else is ever fetched on its behalf. Fonts
 *    embedded in the PDF are loaded from those bytes; missing ones fall back to system fonts.
 *  - `maxImageSize` — an image larger than this is skipped rather than decoded into memory.
 *
 * PDF JavaScript (`enableScripting`) is a PDFViewer option: this viewer uses the core API only,
 * never loads `pdf.sandbox` or `web/pdf_viewer`, and renders no annotation or text layer, so a
 * PDF's scripts, links and form actions have nothing to run in. `PDF_SCRIPTING_ENABLED` records
 * that decision where a test can hold it.
 */
export const PDF_LOAD_OPTIONS = {
  isEvalSupported: false,
  enableXfa: false,
  useWasm: false,
  disableRange: true,
  disableStream: true,
  disableAutoFetch: true,
  maxImageSize: MAX_CANVAS_PIXELS,
} as const;

export const PDF_SCRIPTING_ENABLED = false;

/** The BFF's allowlisted `reason_code`s and what each one tells the reader. */
const REASON_KEYS: Record<string, string> = {
  original_not_pdf: "reader.original.notPdf",
  original_too_large: "reader.original.tooLarge",
  original_not_available: "reader.original.notYet",
  document_restricted: "reader.original.restricted",
};

/**
 * Why the original cannot be shown, as the catalogue key of the note above the text view.
 *
 * The reason code wins when it is one the surface can explain; otherwise the status decides. A
 * 409 without a known reason is NOT assumed to mean "not a PDF": it could be a restriction, and
 * telling a reader a restricted document "is not a PDF" would misstate why it is withheld.
 */
export function unavailableReason(status: number, reasonCode: unknown = null): string {
  if (typeof reasonCode === "string" && reasonCode in REASON_KEYS) return REASON_KEYS[reasonCode]!;
  if (status === 403) return "reader.original.forbidden";
  if (status === 404) return "reader.original.notFound";
  return "reader.original.unavailable";
}
