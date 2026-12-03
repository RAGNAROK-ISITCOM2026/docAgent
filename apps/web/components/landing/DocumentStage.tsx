import type { CSSProperties } from "react";
import { i18n } from "@/lib/i18n";

/**
 * The hero's picture: a page, the passage a claim came from, and the citation bound to it. It
 * shows the mechanism instead of asserting a value proposition in prose.
 *
 * Plain markup, CSS and one inline SVG: no renderer, no canvas, no client JavaScript. Every word
 * on the sheet is real text, so it stays selectable, translatable and legible to a screen
 * reader, and it follows the theme and the reading direction from the same stylesheet as the
 * rest of the page. The sequence uses the shared motion classes, so reduced motion shows the
 * end state at once.
 *
 * The sheet is an illustration of a clause, not a real document: no file is fetched and nothing
 * here is document-derived, so there is no untrusted content to escape.
 */

/** Machine notation, not prose: identical in every locale, as a real reference would be. */
const SHEET_REF = "supplier-agreement · v3";
const SHEET_PAGE = "p.4";
const SHEET_FOLIO = "4 / 12";

type Delay = CSSProperties & { "--d"?: string; "--i"?: number; "--len"?: number };

export async function DocumentStage({
  reference,
  related,
}: {
  reference: string;
  related?: string;
}) {
  const { t } = await i18n();

  return (
    <figure className="stage" aria-label={t("home.stage.label")}>
      <article className="stage-sheet motion-rise" style={{ "--i": 2 } as Delay}>
        <div className="stage-sheet-head">
          <span dir="ltr">{SHEET_REF}</span>
          <span dir="ltr">{SHEET_PAGE}</span>
        </div>
        <h2 className="stage-sheet-title">{t("home.stage.document")}</h2>
        <p className="stage-sheet-section">{t("home.stage.section")}</p>

        <div className="stage-sheet-body">
          <p className="stage-block">
            <span className="stage-block-id" aria-hidden="true">b-11</span>
            7.1 {t("home.stage.b11")}
          </p>
          <p className="stage-block">
            <span className="stage-block-id" aria-hidden="true">b-12</span>
            7.2{" "}
            <mark className="motion-mark" style={{ "--d": "600ms" } as Delay}>
              {t("home.stage.b12.marked")}
            </mark>{" "}
            {t("home.stage.b12.rest")}
            {/* Decoration: the note it points at carries the same reference as text. Hidden
                below the wide layout, where the note sits under the page instead. */}
            <svg className="stage-connector" viewBox="0 0 116 44" fill="none" aria-hidden="true">
              <circle className="motion-fade" cx="3" cy="6" r="2.5" style={{ "--d": "1100ms" } as Delay} />
              <path
                className="motion-draw"
                d="M3 6H48C76 6 80 34 116 34"
                style={{ "--len": 130, "--d": "1150ms", animationDuration: "600ms" } as Delay}
              />
            </svg>
          </p>
          <p className="stage-block">
            <span className="stage-block-id" aria-hidden="true">b-13</span>
            7.3 {t("home.stage.b13")}
          </p>
        </div>
        <div className="stage-sheet-folio" dir="ltr">{SHEET_FOLIO}</div>
      </article>

      <aside className="stage-note motion-rise" aria-label={t("home.stage.note")} style={{ "--d": "1400ms" } as Delay}>
        <p className="stage-note-label">{t("home.stage.questionLabel")}</p>
        <p className="stage-note-question">{t("home.stage.question")}</p>
        <p className="stage-note-answer">{t("home.stage.answer")}</p>
        {/* Notation, not prose: the same reference form a real citation chip uses. */}
        <ul className="stage-cites motion-fade" aria-label={t("home.stage.citations")} style={{ "--d": "1650ms" } as Delay}>
          <li><span className="stage-cite" dir="ltr">{reference}</span></li>
          {related === undefined ? null : (
            <li><span className="stage-cite" dir="ltr">{related}</span></li>
          )}
        </ul>
        {/* State is said in words; the dot only repeats it. */}
        <p className="stage-review motion-fade" style={{ "--d": "1850ms" } as Delay}>
          <span className="stage-review-dot" aria-hidden="true" />
          {t("home.stage.review")}
        </p>
      </aside>
    </figure>
  );
}
