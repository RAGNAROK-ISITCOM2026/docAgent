import Link from "next/link";
import { notFound } from "next/navigation";
import { Breakdown, Flagged, Headline, Note, Provenance } from "@/components/evaluation/Figures";
import { StateBadge } from "@/components/evaluation/StateBadge";
import { serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { findBaseline, readBaselines } from "@/lib/evaluation/baselines";

/**
 * One baseline, in full: its headline, its provenance, every breakdown table it carries and
 * every prose section it carries.
 *
 * The prose matters as much as the figures here. "What this number must not be read as" is a
 * section in all nineteen files, and it is the part that stops `intent_accuracy = 0.9333` being
 * read as report quality. A dashboard that showed the number and dropped the caveat would be
 * accurate and still misleading.
 *
 * `Related` is the only section dropped: it is a list of repository file paths, and those links
 * do not resolve on a screen.
 */
export const dynamic = "force-dynamic";

export default async function BaselinePage({
  params,
}: {
  params: Promise<{ metric: string }>;
}) {
  const { metric } = await params;
  const { t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();

  // `findBaseline` shape-checks the segment and matches it against the files actually read, so
  // a crafted value selects nothing rather than naming a path.
  const baseline = findBaseline(readBaselines(), metric);
  if (baseline === null) notFound();

  const notes = baseline.notes.filter((note) => !/^related$/i.test(note.heading));

  return (
    <div className="stack">
      <div className="page-head motion-rise">
        <p className="page-eyebrow">
          <Link className="ref-link" href="/evaluation">
            {t("evaluation.title")}
          </Link>
        </p>
        <div className="page-head-row">
          <div className="page-head-text">
            <h1>{baseline.title}</h1>
            {baseline.metric === null ? null : (
              <p className="page-lead">
                <code>{baseline.metric}</code>
              </p>
            )}
          </div>
          <StateBadge state={baseline.state} t={t} />
        </div>
      </div>

      <section className="panel stack" aria-labelledby="baseline-figure-title">
        <div className="section-head">
          <h2 id="baseline-figure-title">{t("evaluation.detail.figure")}</h2>
        </div>
        <div className="eval-pair">
          <div className="eval-pair__side stack-tight">
            <Headline baseline={baseline} t={t} />
            <Provenance baseline={baseline} t={t} />
          </div>
          {baseline.flagged.length > 0 ? (
            <div className="eval-pair__side stack-tight">
              <h3 className="eval-pair__title">{t("evaluation.weak.title")}</h3>
              <p className="eval-flagged__note">{t("evaluation.weak.context")}</p>
              {/* No cap: this is the record, and the record is complete. */}
              <Flagged figures={baseline.flagged} t={t} />
            </div>
          ) : null}
        </div>
        <div className="eval-threshold">
          <h3>{t("evaluation.threshold.title")}</h3>
          <p className="eval-threshold__value">
            {baseline.threshold ?? t("evaluation.threshold.unstated")}
          </p>
        </div>
      </section>

      {/* The file's own metadata table, every row of it, so nothing this page chose not to
          promote is lost. An `—` in the source stays an `—`. */}
      <section className="stack-tight" aria-labelledby="baseline-fields-title">
        <div className="section-head">
          <h2 id="baseline-fields-title">{t("evaluation.detail.fields")}</h2>
        </div>
        <div className="table-scroll">
          <table>
            <caption className="eval-table__caption">{t("evaluation.detail.fields")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("evaluation.column.field")}</th>
                <th scope="col">{t("evaluation.column.value")}</th>
              </tr>
            </thead>
            <tbody>
              {baseline.fields.map((field) => (
                <tr key={field.label}>
                  <th scope="row">{field.label}</th>
                  <td className="eval-value-cell">{field.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {baseline.tables.length > 0 ? (
        <section className="stack-tight" aria-labelledby="baseline-tables-title">
          <div className="section-head">
            <h2 id="baseline-tables-title">{t("evaluation.detail.breakdowns")}</h2>
            <span className="num">{String(baseline.tables.length)}</span>
          </div>
          {baseline.tables.map((table, index) => (
            <Breakdown key={`${table.heading}-${index}`} table={table} />
          ))}
        </section>
      ) : null}

      {notes.length > 0 ? (
        <section className="panel stack-tight" aria-labelledby="baseline-notes-title">
          <div className="section-head">
            <h2 id="baseline-notes-title">{t("evaluation.detail.notes")}</h2>
          </div>
          {notes.map((note) => (
            <Note key={note.heading} heading={note.heading} paragraphs={note.paragraphs} />
          ))}
        </section>
      ) : null}
    </div>
  );
}
