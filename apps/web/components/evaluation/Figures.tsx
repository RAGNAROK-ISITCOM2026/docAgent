import type { Translate } from "@/lib/i18n/client";
import type { Baseline, BaselineTable, FlaggedFigure } from "@/lib/evaluation/baselines";

/**
 * The parts of a baseline file that carry numbers.
 *
 * Every string rendered here came out of a file in `evaluation/baselines/`. Nothing is
 * computed, rounded or defaulted, and an absent field renders as absent rather than as a dash
 * that a reader could take for a zero.
 */

/**
 * The headline figure, set as display matter.
 *
 * A figure and not a gauge, on purpose: a gauge needs a scale, a scale needs a target, and the
 * point of this surface is that no target has been defended yet.
 */
export function Headline({ baseline, t }: { baseline: Baseline; t: Translate }) {
  return (
    <div className="eval-headline">
      <p className="eval-headline__label">{t("evaluation.headline.label")}</p>
      <p className="eval-headline__value">{baseline.headline}</p>
      {baseline.metric === null ? null : (
        <p className="eval-headline__metric">
          <code>{baseline.metric}</code>
        </p>
      )}
    </div>
  );
}

/**
 * What pins the headline to something reproducible: commit, config hash, interpreter, dataset,
 * date, and who recorded it. A figure without these is an anecdote, so they sit beside it
 * instead of on a detail page.
 */
export function Provenance({ baseline, t }: { baseline: Baseline; t: Translate }) {
  const items: readonly (readonly [string, string | null])[] = [
    ["evaluation.field.commit", baseline.commit],
    ["evaluation.field.configHash", baseline.configHash],
    ["evaluation.field.dataset", baseline.datasetVersion],
    ["evaluation.field.date", baseline.measurementDate],
    ["evaluation.field.interpreter", baseline.interpreter],
    ["evaluation.field.recordedBy", baseline.recordedBy],
    ["evaluation.field.suite", baseline.suite],
    ["evaluation.field.unit", baseline.unit],
    ["evaluation.field.direction", baseline.direction],
  ];
  const present = items.filter((item): item is readonly [string, string] => item[1] !== null);
  if (present.length === 0) return null;

  return (
    <dl className="eval-provenance">
      {present.map(([key, value]) => (
        <div className="eval-provenance__item" key={key}>
          <dt>{t(key)}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * The figures the baseline file itself bolded.
 *
 * This panel carries the same visual weight as the headline because the measurement's own
 * author gave them the same weight — the overall accuracy and the three weak axes are bolded in
 * the same tables. Promoting the headline and leaving the rest on a detail page would be an
 * editorial decision the data does not support.
 *
 * Each figure keeps its whole row, so a 0.00% is read beside its `n = 3` rather than as a
 * verdict earned on three samples.
 */
export function Flagged({
  figures,
  t,
  limit,
}: {
  figures: readonly FlaggedFigure[];
  t: Translate;
  /** Omitted on the record page, which shows every figure the file flags. */
  limit?: number;
}) {
  if (figures.length === 0) return null;
  const shown = limit === undefined ? figures : figures.slice(0, limit);
  const hidden = figures.length - shown.length;

  return (
    <>
      <ul className="eval-flagged">
        {shown.map((figure, index) => (
          <li className="eval-flagged__item" key={`${figure.table}-${figure.rowLabel}-${index}`}>
            <p className="eval-flagged__value">{figure.value}</p>
            <p className="eval-flagged__what">
              {/* Subject then axis: "ar (MSA) · domain". The parser blanks a row label that is
                  itself a figure, because then it names nothing — so the axis stands alone. */}
              {figure.rowLabel.length > 0 ? (
                <>
                  <span className="eval-flagged__row">{figure.rowLabel}</span>
                  <span aria-hidden="true"> · </span>
                </>
              ) : null}
              <span className="eval-flagged__column">{figure.column}</span>
            </p>
            <p className="subtle">{figure.table}</p>
            {/* The rest of the row, so a flagged cell is never read without its context: this is
                what keeps a 0.00% beside the `n = 3` that produced it. */}
            <dl className="eval-flagged__context">
              {figure.columns.map((column, cell) => {
                const value = figure.row[cell];
                if (cell === 0 || value === undefined || value === figure.value) return null;
                return (
                  <div key={`${column}-${cell}`}>
                    <dt>{column}</dt>
                    <dd>{value}</dd>
                  </div>
                );
              })}
            </dl>
          </li>
        ))}
      </ul>
      {/* Truncation is disclosed with its count, never silent: a trimmed list of weak spots
          presented as the whole list is the same failure as hiding one. */}
      {hidden > 0 ? (
        <p className="note note--warn">
          {t("evaluation.weak.more", { count: String(hidden) })}
        </p>
      ) : null}
    </>
  );
}

/** One breakdown table, verbatim. Figures are tabular so the columns align down the page. */
export function Breakdown({ table }: { table: BaselineTable }) {
  return (
    <div className="table-scroll">
      <table>
        <caption className="eval-table__caption">{table.heading}</caption>
        <thead>
          <tr>
            {table.columns.map((column, index) => (
              <th scope="col" key={`${column}-${index}`}>
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, rowIndex) => (
            <tr key={`${row[0] ?? ""}-${rowIndex}`}>
              {row.map((cell, cellIndex) =>
                cellIndex === 0 ? (
                  <th scope="row" key={cellIndex}>
                    {cell}
                  </th>
                ) : (
                  <td key={cellIndex}>{cell}</td>
                ),
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/**
 * A prose section of the baseline file, rendered as paragraphs.
 *
 * Text only. These files are repository documentation rather than tenant content, and the
 * renderer treats them as data all the same: no markdown becomes markup, and a link written in
 * a file does not become a link on screen.
 */
export function Note({
  heading,
  paragraphs,
}: {
  heading: string;
  paragraphs: readonly string[];
}) {
  return (
    <section className="eval-note">
      <h3>{heading}</h3>
      {paragraphs.map((text, index) => (
        <p key={index}>{text}</p>
      ))}
    </section>
  );
}
