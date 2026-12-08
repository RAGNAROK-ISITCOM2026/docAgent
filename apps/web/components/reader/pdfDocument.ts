import type { PDFDocumentLoadingTask } from "pdfjs-dist/legacy/build/pdf.mjs";
import { PDF_LOAD_OPTIONS } from "./originalOverlay";

/**
 * The one place pdf.js is loaded. Client-only: it is imported lazily from an effect, so the
 * server never evaluates pdf.js and pages without the viewer never download it.
 *
 * The legacy build is used for its broader browser support; the API and the worker come from
 * the same package, so their versions always match. The worker is a bundled asset of this app
 * (`new URL(..., import.meta.url)` → `/_next/static/media/…`), served from our own origin under
 * the existing `worker-src 'self'` — never from a CDN.
 */
export async function openPdf(bytes: Uint8Array): Promise<PDFDocumentLoadingTask> {
  const pdfjs = await import("pdfjs-dist/legacy/build/pdf.mjs");
  if (!pdfjs.GlobalWorkerOptions.workerSrc) {
    pdfjs.GlobalWorkerOptions.workerSrc = new URL(
      "pdfjs-dist/legacy/build/pdf.worker.min.mjs",
      import.meta.url,
    ).toString();
  }
  // The bytes, and the locked-down options — nothing else (see PDF_LOAD_OPTIONS).
  return pdfjs.getDocument({ data: bytes, ...PDF_LOAD_OPTIONS });
}
