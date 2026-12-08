import { MAX_PDF_BYTES, MAX_RENDERED_PAGES, unavailableReason } from "./originalOverlay";

/**
 * Fetching the original and opening it, as one cancellable sequence with injected effects, so
 * the rules that matter are testable without a browser or pdf.js:
 *
 *  - the download is read as a stream and **aborted** the moment it passes the byte cap — it is
 *    never buffered whole and checked afterwards;
 *  - after **every** await the caller's `isCancelled` is consulted; once the viewer has
 *    unmounted nothing is set, and a pdf.js loading task that exists by then is destroyed, so
 *    its worker-side document is released rather than leaked.
 */

/** The parts of a pdf.js document the viewer uses, so a test can stand one in. */
export type PdfDocLike = {
  readonly numPages: number;
  getPage(number: number): Promise<{ getViewport(params: { scale: number }): { width: number; height: number } }>;
};

export type PdfTaskLike<D extends PdfDocLike> = {
  readonly promise: Promise<D>;
  destroy(): Promise<void>;
};

export type LoadOutcome<D extends PdfDocLike> =
  | {
      readonly kind: "loaded";
      readonly doc: D;
      readonly sizes: readonly { width: number; height: number }[];
      readonly total: number;
    }
  | { readonly kind: "unavailable"; readonly messageKey: string }
  | { readonly kind: "cancelled" };

/**
 * Reads a body up to `maxBytes`. Returns the bytes, `"too_large"` (the stream is cancelled at
 * once), or `"cancelled"` when the caller went away mid-read.
 */
export async function readCapped(
  body: ReadableStream<Uint8Array>,
  maxBytes: number,
  isCancelled: () => boolean,
): Promise<Uint8Array | "too_large" | "cancelled"> {
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (isCancelled()) {
      await reader.cancel().catch(() => undefined);
      return "cancelled";
    }
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel().catch(() => undefined);
      return "too_large";
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

async function reasonCodeOf(response: Response): Promise<unknown> {
  try {
    const body: unknown = await response.json();
    return typeof body === "object" && body !== null ? (body as { reason_code?: unknown }).reason_code : null;
  } catch {
    return null;
  }
}

export async function loadOriginal<D extends PdfDocLike>(deps: {
  readonly url: string;
  readonly fetchImpl: (url: string) => Promise<Response>;
  readonly open: (bytes: Uint8Array) => Promise<PdfTaskLike<D>>;
  readonly isCancelled: () => boolean;
  /** Told about the loading task as soon as it exists, so an unmount can destroy it. */
  readonly onTask: (task: PdfTaskLike<D>) => void;
  readonly maxBytes?: number;
}): Promise<LoadOutcome<D>> {
  const cancelled = { kind: "cancelled" } as const;
  const unavailable = (messageKey: string) => ({ kind: "unavailable", messageKey }) as const;
  const maxBytes = deps.maxBytes ?? MAX_PDF_BYTES;

  let response: Response;
  try {
    response = await deps.fetchImpl(deps.url);
  } catch {
    return deps.isCancelled() ? cancelled : unavailable("reader.original.unavailable");
  }
  if (deps.isCancelled()) {
    await response.body?.cancel().catch(() => undefined);
    return cancelled;
  }
  if (!response.ok) {
    const reason = await reasonCodeOf(response);
    return deps.isCancelled() ? cancelled : unavailable(unavailableReason(response.status, reason));
  }
  if (Number(response.headers.get("content-length") ?? 0) > maxBytes || response.body === null) {
    await response.body?.cancel().catch(() => undefined);
    return unavailable(response.body === null ? "reader.original.unreadable" : "reader.original.tooLarge");
  }

  const bytes = await readCapped(response.body, maxBytes, deps.isCancelled);
  if (bytes === "cancelled") return cancelled;
  if (bytes === "too_large") return unavailable("reader.original.tooLarge");

  let task: PdfTaskLike<D> | null = null;
  try {
    task = await deps.open(bytes);
    if (deps.isCancelled()) {
      await task.destroy().catch(() => undefined);
      return cancelled;
    }
    deps.onTask(task);
    const doc = await task.promise;
    if (deps.isCancelled()) {
      await task.destroy().catch(() => undefined);
      return cancelled;
    }
    const sizes: { width: number; height: number }[] = [];
    for (let number = 1; number <= Math.min(doc.numPages, MAX_RENDERED_PAGES); number += 1) {
      const viewport = (await doc.getPage(number)).getViewport({ scale: 1 });
      if (deps.isCancelled()) {
        await task.destroy().catch(() => undefined);
        return cancelled;
      }
      sizes.push({ width: viewport.width, height: viewport.height });
    }
    return { kind: "loaded", doc, sizes, total: doc.numPages };
  } catch {
    // Closed: a PDF pdf.js refuses is not drawn at all; the text view shows what was extracted.
    if (task !== null) await task.destroy().catch(() => undefined);
    return deps.isCancelled() ? cancelled : unavailable("reader.original.unreadable");
  }
}
