"use client";

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import type { PDFDocumentLoadingTask, PDFDocumentProxy } from "pdfjs-dist/legacy/build/pdf.mjs";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { translator, type Translate } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import type { DocumentTextPage } from "@/lib/contracts";
import { OriginalPage, type PageSize } from "./OriginalPage";
import { loadOriginal } from "./originalLoader";
import { LEGEND_KINDS, ZOOM_STEP, clampZoom, fitWidthZoom } from "./originalOverlay";
import { openPdf } from "./pdfDocument";

type Loaded = {
  readonly doc: PDFDocumentProxy;
  readonly sizes: readonly PageSize[];
  readonly total: number;
};

type Zoom = { readonly mode: "fit" } | { readonly mode: "manual"; readonly value: number };

/**
 * The original uploaded PDF, page by page, with what extraction found drawn on top.
 *
 * The bytes come from the BFF (`/api/documents/{id}/versions/{version}/original`), same origin,
 * never cached. pdf.js runs locked down (`PDF_LOAD_OPTIONS`): no eval, no XFA, no WebAssembly,
 * no fetch of anything but these bytes, no scripting, no annotation or text layer. When the
 * original cannot be shown — not a PDF (409), not yours to read (403), gone (404), too large,
 * unreadable — `onUnavailable` hands a catalogue key to the parent, which switches to the text
 * view and says why.
 */
export function OriginalViewer({
  documentId,
  versionId,
  pages,
  locale,
  onUnavailable,
}: {
  documentId: string;
  versionId: string;
  pages: readonly DocumentTextPage[];
  locale: Locale;
  onUnavailable: (messageKey: string) => void;
}) {
  const t = translator(locale);
  const reducedMotion = useReducedMotion();
  const viewerId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const unavailable = useRef(onUnavailable);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [zoom, setZoom] = useState<Zoom>({ mode: "fit" });
  const [containerWidth, setContainerWidth] = useState(0);
  const [current, setCurrent] = useState(1);
  const byNumber = useMemo(() => new Map(pages.map((page) => [page.page_number, page])), [pages]);

  useEffect(() => {
    unavailable.current = onUnavailable;
  }, [onUnavailable]);

  useEffect(() => {
    let cancelled = false;
    let task: PDFDocumentLoadingTask | null = null;
    void loadOriginal<PDFDocumentProxy>({
      url: `/api/documents/${encodeURIComponent(documentId)}/versions/${encodeURIComponent(versionId)}/original`,
      fetchImpl: (url) => fetch(url, { cache: "no-store" }),
      open: openPdf,
      isCancelled: () => cancelled,
      onTask: (created) => {
        task = created as PDFDocumentLoadingTask;
      },
    }).then((outcome) => {
      if (cancelled || outcome.kind === "cancelled") return;
      if (outcome.kind === "unavailable") unavailable.current(outcome.messageKey);
      else setLoaded({ doc: outcome.doc, sizes: outcome.sizes, total: outcome.total });
    });
    return () => {
      cancelled = true;
      // The loader also destroys a task it creates after this point (see originalLoader.ts).
      void task?.destroy();
    };
  }, [documentId, versionId]);

  useEffect(() => {
    const element = rootRef.current;
    if (element === null || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      setContainerWidth(entry?.contentRect.width ?? 0);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const widest = loaded === null ? 0 : Math.max(...loaded.sizes.map((size) => size.width), 1);
  const scale = zoom.mode === "fit" ? fitWidthZoom(containerWidth - 32, widest) : zoom.value;
  const pageCount = loaded?.sizes.length ?? 0;
  const pageId = (number: number) => `${viewerId}-page-${number}`;

  const goTo = (number: number) => {
    const target = Math.min(Math.max(1, number), pageCount);
    document.getElementById(pageId(target))?.scrollIntoView({
      block: "start",
      behavior: reducedMotion ? "auto" : "smooth",
    });
  };
  const onCurrent = useCallback((number: number) => setCurrent(number), []);

  return (
    <div className="pdf-viewer" ref={rootRef}>
      {loaded === null ? (
        <div className="pdf-viewer__loading" role="status">
          <div className="pdf-page pdf-page--ghost motion-skeleton" aria-hidden="true" />
          <p className="muted">{t("reader.original.loading")}</p>
        </div>
      ) : (
        <>
          <Toolbar
            t={t}
            current={current}
            pageCount={pageCount}
            scale={scale}
            fit={zoom.mode === "fit"}
            onPage={goTo}
            onZoom={(next) => setZoom(next === "fit" ? { mode: "fit" } : { mode: "manual", value: clampZoom(next) })}
          />
          <Legend t={t} />
          <p className="pdf-viewer__hint muted">{t("reader.original.hint")}</p>
          {loaded.total > loaded.sizes.length ? (
            <p className="notice">{t("reader.original.truncated", { count: loaded.sizes.length })}</p>
          ) : null}
          <div className="pdf-viewer__pages">
            {loaded.sizes.map((size, index) => (
              <OriginalPage
                key={index + 1}
                doc={loaded.doc}
                pageNumber={index + 1}
                size={size}
                zoom={scale}
                textPage={byNumber.get(index + 1)}
                documentId={documentId}
                locale={locale}
                domId={pageId(index + 1)}
                onCurrent={onCurrent}
              />
            ))}
          </div>
        </>
      )}
    </div>
  );
}

function Toolbar({
  t,
  current,
  pageCount,
  scale,
  fit,
  onPage,
  onZoom,
}: {
  t: Translate;
  current: number;
  pageCount: number;
  scale: number;
  fit: boolean;
  onPage: (page: number) => void;
  onZoom: (next: number | "fit") => void;
}) {
  return (
    <div className="pdf-toolbar" role="toolbar" aria-label={t("reader.original.toolbar")}>
      <div className="pdf-toolbar__group">
        <button
          type="button"
          className="pdf-tool"
          aria-label={t("reader.original.prev")}
          disabled={current <= 1}
          onClick={() => onPage(current - 1)}
        >
          <Chevron flip />
        </button>
        <span className="pdf-toolbar__pages">{t("reader.original.pageOf", { page: current, total: pageCount })}</span>
        <button
          type="button"
          className="pdf-tool"
          aria-label={t("reader.original.next")}
          disabled={current >= pageCount}
          onClick={() => onPage(current + 1)}
        >
          <Chevron />
        </button>
      </div>
      <div className="pdf-toolbar__group">
        <button type="button" className="pdf-tool" aria-label={t("reader.original.zoomOut")} onClick={() => onZoom(scale - ZOOM_STEP)}>
          <span aria-hidden="true">−</span>
        </button>
        <span className="pdf-toolbar__zoom">{t("reader.original.zoom", { percent: Math.round(scale * 100) })}</span>
        <button type="button" className="pdf-tool" aria-label={t("reader.original.zoomIn")} onClick={() => onZoom(scale + ZOOM_STEP)}>
          <span aria-hidden="true">+</span>
        </button>
        <button type="button" className="pdf-tool pdf-tool--text" aria-pressed={fit} onClick={() => onZoom("fit")}>
          {t("reader.original.fitWidth")}
        </button>
        <button
          type="button"
          className="pdf-tool pdf-tool--text"
          aria-pressed={!fit && Math.abs(scale - 1) < 0.001}
          onClick={() => onZoom(1)}
        >
          {t("reader.original.actualSize")}
        </button>
      </div>
    </div>
  );
}

/** "Next" points the way the line is read; CSS mirrors the glyph in Arabic. */
function Chevron({ flip = false }: { flip?: boolean }) {
  return (
    <svg viewBox="0 0 16 16" className={`dga-icon pdf-tool__chevron${flip ? " pdf-tool__chevron--back" : ""}`} aria-hidden="true" focusable="false">
      <path d="M6 3.5L10.5 8 6 12.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function Legend({ t }: { t: Translate }) {
  return (
    <div className="pdf-legend">
      <p className="pdf-legend__title" id="pdf-legend-title">
        {t("reader.original.legend")}
      </p>
      <ul className="pdf-legend__list" aria-labelledby="pdf-legend-title">
        {LEGEND_KINDS.map((kind) => (
          <li key={kind} className="pdf-legend__item">
            <span className={`ov-swatch ov-swatch--${kind}`} aria-hidden="true" />
            {t(`reader.original.kind.${kind}`)}
          </li>
        ))}
      </ul>
    </div>
  );
}
