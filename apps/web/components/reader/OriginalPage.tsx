"use client";

import { useEffect, useId, useRef, useState } from "react";
import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist/legacy/build/pdf.mjs";
import { translator, type Translate } from "@/lib/i18n/client";
import { directionOf, directionOfLanguage, type Locale } from "@/lib/i18n/config";
import type { DocumentTextPage } from "@/lib/contracts";
import { asDisplayText } from "@/lib/sanitize";
import { asBlockScope, isSameScope, selectBlockScope, useBlockScope } from "./blockScope";
import {
  canvasScale,
  confidencePercent,
  positionedBlocks,
  scaleRect,
  type PixelRect,
  type PositionedBlock,
} from "./originalOverlay";

export type PageSize = { readonly width: number; readonly height: number };

/** How much of a block's text a tooltip shows; the text view has the rest. */
const TOOLTIP_CHARS = 600;
const TOOLTIP_WIDTH = 288;

/**
 * One page of the original PDF with its extracted blocks drawn on top.
 *
 * The canvas is drawn only while the page is near the viewport and released when it scrolls far
 * away, so a long document holds a handful of canvases, not hundreds. Each box is a native
 * button in reading order: Tab walks the blocks as a reader would, Enter or Space selects one as
 * the scope of the next question (the same `blockScope` store the text view uses), and hover or
 * focus shows what was extracted — as plain, bidi-isolated text, never markup.
 *
 * Box positions are in the page frame (`bbox` is left/top based), so they use physical `left` and
 * `top` on purpose: the page is a picture, and it does not mirror in Arabic. The chrome around it
 * does.
 */
export function OriginalPage({
  doc,
  pageNumber,
  size,
  zoom,
  textPage,
  documentId,
  locale,
  domId,
  onCurrent,
}: {
  doc: PDFDocumentProxy;
  pageNumber: number;
  size: PageSize;
  zoom: number;
  textPage: DocumentTextPage | undefined;
  documentId: string;
  locale: Locale;
  domId: string;
  onCurrent: (page: number) => void;
}) {
  const t = translator(locale);
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [near, setNear] = useState(false);
  const [drawn, setDrawn] = useState(false);
  const [active, setActive] = useState<string | null>(null);
  const selected = useBlockScope(documentId);
  const width = size.width * zoom;
  const height = size.height * zoom;
  const blocks = positionedBlocks(textPage);

  useEffect(() => {
    const element = frameRef.current;
    if (element === null) return;
    if (typeof IntersectionObserver === "undefined") {
      setNear(true);
      return;
    }
    const nearby = new IntersectionObserver(([entry]) => setNear(entry?.isIntersecting ?? false), {
      rootMargin: "1200px 0px",
    });
    const reading = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting) onCurrent(pageNumber);
      },
      { threshold: 0.5 },
    );
    nearby.observe(element);
    reading.observe(element);
    return () => {
      nearby.disconnect();
      reading.disconnect();
    };
  }, [pageNumber, onCurrent]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (canvas === null) return;
    if (!near) {
      // Released, not hidden: a zero-sized canvas gives its backing store back.
      canvas.width = 0;
      canvas.height = 0;
      setDrawn(false);
      return;
    }
    let task: RenderTask | null = null;
    let cancelled = false;
    doc
      .getPage(pageNumber)
      .then((page) => {
        if (cancelled) return;
        const viewport = page.getViewport({ scale: zoom });
        const ratio = canvasScale(viewport.width, viewport.height, window.devicePixelRatio);
        canvas.width = Math.floor(viewport.width * ratio);
        canvas.height = Math.floor(viewport.height * ratio);
        task = page.render({
          canvas,
          viewport,
          ...(ratio === 1 ? {} : { transform: [ratio, 0, 0, ratio, 0, 0] }),
        });
        return task.promise.then(() => {
          if (!cancelled) setDrawn(true);
        });
      })
      // Fails open on the picture only: a cancelled render (zoom, scroll) or a page pdf.js cannot
      // draw leaves the placeholder, and the boxes and the text view still say what was found.
      .catch(() => undefined);
    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [doc, pageNumber, zoom, near]);

  return (
    <div
      id={domId}
      ref={frameRef}
      className="pdf-page"
      role="group"
      aria-label={t("reader.original.page", { page: pageNumber })}
      style={{ width, height }}
    >
      <canvas ref={canvasRef} className="pdf-page__canvas" aria-hidden="true" style={{ width, height }} />
      {drawn ? null : <div className="pdf-page__placeholder motion-skeleton" aria-hidden="true" />}
      <div className="pdf-page__overlay">
        {blocks.map((positioned, index) => (
          <OverlayBox
            key={`${positioned.block.block_id}-${index}`}
            positioned={positioned}
            index={index}
            rect={scaleRect(positioned.unit, width, height)}
            page={{ number: pageNumber, width }}
            documentId={documentId}
            selected={selected}
            active={active}
            setActive={setActive}
            t={t}
            locale={locale}
          />
        ))}
      </div>
      {blocks.length === 0 ? <p className="pdf-page__note">{t("reader.original.noPositions")}</p> : null}
      <span className="pdf-page__number" aria-hidden="true">
        p.{pageNumber}
      </span>
    </div>
  );
}

function OverlayBox({
  positioned,
  index,
  rect,
  page,
  documentId,
  selected,
  active,
  setActive,
  t,
  locale,
}: {
  positioned: PositionedBlock;
  index: number;
  rect: PixelRect;
  page: { readonly number: number; readonly width: number };
  documentId: string;
  selected: ReturnType<typeof useBlockScope>;
  active: string | null;
  setActive: (update: (current: string | null) => string | null) => void;
  t: Translate;
  locale: Locale;
}) {
  const tipId = useId();
  const { block, kind } = positioned;
  // The locator only — page and id — validated in the alphabet `blockScope` sends.
  const scope = asBlockScope({ page_number: page.number, block_id: block.block_id });
  const pressed = scope !== null && isSameScope(selected, scope);
  const key = `${index}`;
  const open = active === key;
  const values = { kind: t(`reader.original.kind.${kind}`), n: index + 1, page: page.number };

  const show = () => setActive(() => key);
  const hide = () => setActive((current) => (current === key ? null : current));

  return (
    <>
      <button
        type="button"
        {...(scope === null ? {} : { id: `block-${scope.page_number}-${scope.block_id}` })}
        className={`ov-box ov-box--${kind}`}
        data-selected={pressed}
        style={{ left: rect.left, top: rect.top, width: rect.width, height: rect.height }}
        aria-label={t(scope === null ? "reader.original.block.unselectable" : "reader.original.block", values)}
        {...(scope === null ? {} : { "aria-pressed": pressed })}
        {...(open ? { "aria-describedby": tipId } : {})}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        onKeyDown={(event) => {
          // A tooltip must be dismissible without moving focus (WCAG 1.4.13).
          if (event.key === "Escape" && open) {
            event.stopPropagation();
            hide();
          }
        }}
        onClick={() => {
          if (scope !== null) selectBlockScope(documentId, pressed ? null : scope);
        }}
      />
      {open ? (
        <BlockTooltip
          id={tipId}
          positioned={positioned}
          rect={rect}
          pageWidth={page.width}
          label={values.kind}
          t={t}
          locale={locale}
          onEnter={show}
          onLeave={hide}
        />
      ) : null}
    </>
  );
}

export function BlockTooltip({
  id,
  positioned,
  rect,
  pageWidth,
  label,
  t,
  locale,
  onEnter,
  onLeave,
}: {
  id: string;
  positioned: PositionedBlock;
  rect: PixelRect;
  pageWidth: number;
  label: string;
  t: Translate;
  locale: Locale;
  onEnter: () => void;
  onLeave: () => void;
}) {
  const { block, kind } = positioned;
  const text = asDisplayText(block.text, TOOLTIP_CHARS);
  const percent = confidencePercent(block.confidence);
  const below = rect.top < 220;
  const left = Math.max(4, Math.min(rect.left, pageWidth - TOOLTIP_WIDTH - 4));
  const dir = block.language ? directionOfLanguage(block.language) : directionOf(locale);

  return (
    <div
      id={id}
      role="tooltip"
      // Chrome follows the interface direction; the page under it does not mirror.
      dir={directionOf(locale)}
      className={`ov-tip ov-tip--${kind}`}
      data-placement={below ? "below" : "above"}
      style={{
        left,
        width: Math.min(TOOLTIP_WIDTH, pageWidth - 8),
        top: below ? rect.top + rect.height + 8 : rect.top - 8,
      }}
      onMouseEnter={onEnter}
      onMouseLeave={onLeave}
    >
      <span className="ov-tip__head">
        <span className={`ov-swatch ov-swatch--${kind}`} aria-hidden="true" />
        <span className="ov-tip__kind">{label}</span>
        <span className="ov-tip__confidence">
          {percent === null
            ? t("reader.original.confidence.unknown")
            : t("reader.original.confidence", { percent })}
        </span>
      </span>
      {text.length === 0 ? (
        <span className="ov-tip__empty">{t("reader.original.emptyBlock")}</span>
      ) : (
        <bdi className="dga-untrusted-text ov-tip__text" dir={dir}>
          {text}
        </bdi>
      )}
    </div>
  );
}
