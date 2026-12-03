import Link from "next/link";
import { notFound } from "next/navigation";
import { EmptyPanel } from "@/components/Panels";
import { Flagged, Headline, Note, Provenance } from "@/components/evaluation/Figures";
import { RegistryTable } from "@/components/evaluation/RegistryTable";
import { StateBadge } from "@/components/evaluation/StateBadge";
import { serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import {
  FAMILIES,
  familyOf,
  readBaselines,
  tally,
  type Baseline,
  type Family,
} from "@/lib/evaluation/baselines";

/**
 * Evaluation Dashboard.
 *
 * Spec 12's eighth surface, and the only one of the ten that needs no API: its source is
 * `evaluation/baselines/`, nineteen files in this repository, each holding either a measured
 * figure pinned to a commit or the word `unmeasured`. A server component reads them directly.
 *
 * The editorial rule this page is built around: **`unmeasured` renders as `unmeasured`.** Fourteen
 * panels showing a plausible number would be worse than no dashboard at all, because a
 * fabricated metric is indistinguishable from a measured one once it is on a screen. So nothing
 * here averages, interpolates, scores or defaults — every figure is a string lifted out of a
 * file, and the registry tables list all nineteen rows rather than only the two with numbers in
 * them.
 *
 * It also refuses to be a scoreboard. The measured baseline's weak axes sit beside its headline
 * at the same weight, because the measurement's own author bolded them at the same weight, and
 * the "no threshold" decision is shown with its reason rather than as a blank cell.
 *
 * No tenant content, no document and no personal data passes through this surface: it reads
 * repository files about the system's own quality, which is why it carries no content
 * affordance check beyond having a session at all.
 */
export const dynamic = "force-dynamic";

/**
 * Spec 12 names four panels for this surface. The registry's file-name prefixes are mapped onto
 * them here so the page can answer "what do we know about OCR quality" with a count rather than
 * a chart, and can say outright that **cost has no file at all** — an absence a dashboard built
 * from a fixed list of panels would have hidden behind an empty graph.
 */
const SPEC_PANELS: readonly { readonly key: string; readonly matches: (id: string) => boolean }[] = [
  { key: "ocr", matches: (id) => id.startsWith("ocr-") },
  {
    key: "retrieval",
    matches: (id) => id.startsWith("rag-") && id !== "rag-citation-accuracy" && id !== "rag-insufficient-evidence-rate",
  },
  {
    key: "faithfulness",
    matches: (id) => id === "rag-citation-accuracy" || id === "rag-insufficient-evidence-rate",
  },
  { key: "cost", matches: (id) => id.includes("cost") || id.includes("budget") },
];

const COUNTED = ["measured", "unmeasured", "unverified", "unstated"] as const;

export default async function EvaluationPage() {
  const { t } = await i18n();
  // Identity is still re-read. The shell redirects an anonymous request already, and a surface
  // that skipped the check because its data is not tenant-scoped would be the one exception
  // somebody later copies into a surface where it matters.
  const session = await serverSession();
  if (session === null) notFound();

  const registry = readBaselines();

  if (registry.kind === "unreadable") {
    return (
      <div className="stack">
        <div className="page-head motion-rise">
          <h1>{t("evaluation.title")}</h1>
          <p className="page-lead">{t("evaluation.lead")}</p>
        </div>
        {/* Not an empty dashboard: "the files are not readable from here" and "nothing has been
            measured" are different facts, and the first must not render as the second. */}
        <div className="state-card state-card--error" role="alert">
          <p className="state-card__title">{t("evaluation.unreadable.title")}</p>
          <p>{t(`evaluation.unreadable.${registry.reason}`)}</p>
        </div>
      </div>
    );
  }

  const { baselines } = registry;
  const counts = tally(baselines);
  // Derived, never typed in: if someone measures a third metric tomorrow this page says so
  // without being edited, and if a file is deleted it stops claiming the file exists.
  const measured = baselines.filter((baseline) => baseline.state === "measured");
  const byFamily = new Map<Family, Baseline[]>(FAMILIES.map((family) => [family, []]));
  for (const baseline of baselines) byFamily.get(familyOf(baseline))?.push(baseline);

  return (
    <div className="stack">
      <div className="page-head motion-rise">
        <p className="page-eyebrow">{t("evaluation.eyebrow")}</p>
        <h1>{t("evaluation.title")}</h1>
        <p className="page-lead">{t("evaluation.lead")}</p>
      </div>

      {/* The ledger first: what is measured, what never was, what was attempted and did not
          complete. The proportion is this surface's headline finding. */}
      <section className="panel eval-ledger stack-tight" aria-labelledby="eval-ledger-title">
        <h2 id="eval-ledger-title">{t("evaluation.ledger.title")}</h2>
        <ul className="eval-counts">
          {COUNTED.filter((state) => counts[state] > 0).map((state) => (
            <li className="eval-counts__item" key={state}>
              <span className="eval-counts__n">{String(counts[state])}</span>
              <StateBadge state={state} t={t} />
              <span className="subtle">{t(`evaluation.state.${state}.what`)}</span>
            </li>
          ))}
        </ul>
        <p className="muted">{t("evaluation.ledger.body", { total: String(baselines.length) })}</p>
      </section>

      {measured.length === 0 ? (
        <EmptyPanel
          title={t("evaluation.measured.none.title")}
          body={t("evaluation.measured.none.body")}
        />
      ) : (
        measured.map((baseline) => (
          <section
            className="panel stack"
            key={baseline.id}
            aria-labelledby={`eval-${baseline.id}-title`}
          >
            <div className="section-head">
              <h2 id={`eval-${baseline.id}-title`}>{baseline.title}</h2>
              <StateBadge state={baseline.state} t={t} />
            </div>

            {/* Two equal columns, not a figure with a footnote. The author of the measurement
                bolded the headline and the weak axes in the same tables; giving the headline the
                bigger box would be a claim the file does not make. */}
            <div className="eval-pair">
              <div className="eval-pair__side stack-tight">
                <Headline baseline={baseline} t={t} />
                <Provenance baseline={baseline} t={t} />
              </div>

              {baseline.flagged.length > 0 ? (
                <div className="eval-pair__side stack-tight">
                  <h3 className="eval-pair__title">{t("evaluation.weak.title")}</h3>
                  <p className="muted">{t("evaluation.weak.lead")}</p>
                  <p className="eval-flagged__note">{t("evaluation.weak.context")}</p>
                  {/* Capped here and uncapped on the record page. `unit-coverage.md` flags ten
                      figures and `structure-selection.md` four; ten in a column turns the three
                      that matter into a list nobody reads to the end of. */}
                  <Flagged figures={baseline.flagged} t={t} limit={6} />
                </div>
              ) : null}
            </div>

            {/* The threshold decision, never a blank cell. "No threshold" is a position that was
                argued for, and the argument is in the file. */}
            <div className="eval-threshold">
              <h3>{t("evaluation.threshold.title")}</h3>
              <p className="eval-threshold__value">
                {baseline.threshold ?? t("evaluation.threshold.unstated")}
              </p>
              {baseline.notes
                .filter((note) => /threshold|floor/i.test(note.heading))
                .map((note) => (
                  <Note key={note.heading} heading={note.heading} paragraphs={note.paragraphs} />
                ))}
            </div>

            {/* The caveat section is part of the measurement, not an appendix to it. */}
            {baseline.notes
              .filter((note) => /must not be read as/i.test(note.heading))
              .map((note) => (
                <div className="eval-caveat" key={note.heading}>
                  <Note heading={note.heading} paragraphs={note.paragraphs} />
                </div>
              ))}

            <p>
              <Link className="ref-link" href={`/evaluation/${baseline.id}`}>
                {t("evaluation.open")}
              </Link>
            </p>
          </section>
        ))
      )}

      {/* What spec 12 asks this surface to show, against what the registry holds. The `cost` row
          resolves to nothing, and saying so is the only honest render of it. */}
      <section className="panel stack-tight" aria-labelledby="eval-panels-title">
        <h2 id="eval-panels-title">{t("evaluation.panels.title")}</h2>
        <p className="muted">{t("evaluation.panels.lead")}</p>
        <div className="table-scroll">
          <table>
            <caption className="eval-table__caption">{t("evaluation.panels.title")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("evaluation.panels.column.panel")}</th>
                <th scope="col">{t("evaluation.panels.column.files")}</th>
                <th scope="col">{t("evaluation.panels.column.measured")}</th>
              </tr>
            </thead>
            <tbody>
              {SPEC_PANELS.map((panel) => {
                const matched = baselines.filter((baseline) => panel.matches(baseline.id));
                const withFigure = matched.filter((baseline) => baseline.state === "measured");
                return (
                  <tr key={panel.key}>
                    <th scope="row">{t(`evaluation.panels.${panel.key}`)}</th>
                    <td>
                      {matched.length === 0 ? (
                        <span className="eval-absent">{t("evaluation.panels.noFile")}</span>
                      ) : (
                        String(matched.length)
                      )}
                    </td>
                    <td>{matched.length === 0 ? "" : String(withFigure.length)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* Every file, grouped the way the registry groups itself. Nothing is filtered out. */}
      {FAMILIES.map((family) => {
        const rows = byFamily.get(family) ?? [];
        if (rows.length === 0) return null;
        return (
          <section className="stack-tight" key={family} aria-labelledby={`eval-family-${family}`}>
            <div className="section-head">
              <h2 id={`eval-family-${family}`}>{t(`evaluation.family.${family}`)}</h2>
              <span className="num">{String(rows.length)}</span>
            </div>
            <RegistryTable baselines={rows} caption={t(`evaluation.family.${family}`)} t={t} />
          </section>
        );
      })}

      <div className="panel panel--sunken stack-tight">
        <h2>{t("evaluation.source.title")}</h2>
        <p className="muted">{t("evaluation.source.body")}</p>
      </div>
    </div>
  );
}
