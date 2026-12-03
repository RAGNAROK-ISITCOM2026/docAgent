import { DocumentText } from "@/components/DocumentText";
import { SeverityBadge, StatusBadge } from "@/components/audit/Severity";
import { formatDateTime } from "@/lib/format";
import type { Translate } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";
import { CLAIM_SUPPORT_VALUES, type AuditorOutput, type Finding } from "@/lib/contracts";

/**
 * One finding, with its evidence.
 *
 * The schema's own words: "an accusation without a page and a block is not actionable and cannot
 * be refuted". `evidence` is `minItems: 1`, so an empty evidence array is treated as a producer
 * defect to disclose rather than a card to render quietly — a finding you cannot check is worse
 * than no finding, because it looks like one you can.
 *
 * Three different kinds of string arrive here and each is handled differently:
 *
 *  - `type`, `severity`, `status`, `detected_by` are **contract enums** → translated labels.
 *  - `summary_key` and `resolution_key` are **catalogue keys** chosen by the producing agent.
 *    Translated when this app's catalogue knows them, rendered as a mono reference when it does
 *    not, and never rendered as prose — a key that fell through to being printed as a sentence
 *    is how generated text would reach the screen looking like system copy.
 *  - `summary` and `resolution_note` are **document-derived prose**: personal data, displayed
 *    and never logged, so they go through `DocumentText` (escaped, bidi-isolated, capped).
 */

/** `summary_key` / `resolution_key`: `^[a-z0-9._]+$`, which admits the underscore that
 *  `lib/sanitize.ts: asMessageKey` deliberately refuses for the API's own `^[a-z0-9.]+$` keys.
 *  A separate validator rather than a loosened one — the two patterns are different contracts. */
const CATALOGUE_KEY = /^[a-z0-9._]{1,128}$/;

function asCatalogueKey(value: unknown): string | null {
  return typeof value === "string" && CATALOGUE_KEY.test(value) ? value : null;
}

/**
 * Renders a producer-chosen catalogue key: its translation if we hold one, otherwise the key
 * itself as a machine reference with a note that it is untranslated. Never a fallback to prose.
 */
function CatalogueLine({ value, label, t }: { value: unknown; label: string; t: Translate }) {
  const key = asCatalogueKey(value);
  if (key === null) return null;
  const translated = t(key);
  // `translator` returns the key itself when the catalogue has no entry — that is the signal.
  const known = translated !== key;
  return (
    <p className="finding-line">
      <span className="finding-line__label">{label}</span>{" "}
      {known ? (
        <span>{translated}</span>
      ) : (
        <>
          <code className="finding-line__key">{key}</code>{" "}
          <span className="subtle">{t("audit.key.untranslated")}</span>
        </>
      )}
    </p>
  );
}

export function FindingCard({
  finding,
  locale,
  dir,
  t,
  index,
}: {
  finding: Finding;
  locale: Locale;
  dir: Direction;
  t: Translate;
  index: number;
}) {
  const evidence = Array.isArray(finding.evidence) ? finding.evidence : [];
  const claimIds = Array.isArray(finding.claim_ids) ? finding.claim_ids : [];

  return (
    <article
      className="finding motion-rise"
      style={{ ["--i" as string]: String(Math.min(index, 8)) }}
      aria-labelledby={`finding-${finding.finding_id}-title`}
    >
      <header className="finding__head">
        <h3 id={`finding-${finding.finding_id}-title`} className="finding__title">
          {t(`audit.type.${finding.type}`)}
        </h3>
        <div className="finding__marks">
          <SeverityBadge severity={finding.severity} t={t} />
          <StatusBadge
            status={finding.status}
            reviewRecordId={
              typeof finding.review_record_id === "string" ? finding.review_record_id : undefined
            }
            t={t}
          />
        </div>
      </header>

      <div className="finding__body">
        <CatalogueLine value={finding.summary_key} label={t("audit.finding.summary")} t={t} />

        {/* Document-derived prose. Escaped, bidi-isolated, capped — and never logged. */}
        <DocumentText value={finding.summary} fallbackDir={dir} />

        <CatalogueLine value={finding.resolution_key} label={t("audit.finding.resolution")} t={t} />
        {/* A suggestion only: the schema says it "grants nothing and performs nothing", so there
            is no button beside it. Nothing on this surface acts on a finding. */}
        {asCatalogueKey(finding.resolution_key) === null ? null : (
          <p className="subtle">{t("audit.finding.resolution.advisory")}</p>
        )}

        <DocumentText value={finding.resolution_note} fallbackDir={dir} />
      </div>

      {/* The apparatus, in the margin: where the problem is, who said so, how sure, and when. */}
      <div className="finding__apparatus">
        <div className="apparatus">
          <span className="apparatus-ref">{t("audit.finding.evidence")}</span>
          {evidence.length === 0 ? (
            // `evidence` is minItems: 1. An empty array is a producer defect and is named as
            // one, because a finding with no provenance cannot be contested.
            <span className="finding__no-evidence">{t("audit.finding.noEvidence")}</span>
          ) : (
            <ul className="finding-cites">
              {evidence.map((provenance) => (
                <li
                  key={`${provenance.version_id}:${provenance.page_number}:${provenance.block_id}`}
                  className="citation-print"
                  data-page={String(provenance.page_number)}
                  data-block={provenance.block_id}
                >
                  {/* Page and block as text. This surface carries no document pane to scroll,
                      so the reference is marginalia rather than a control that goes nowhere. */}
                  <span className="apparatus-ref">
                    {t("audit.finding.locator", {
                      page: String(provenance.page_number),
                      block: provenance.block_id,
                    })}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <dl className="finding__meta">
          <div>
            <dt>{t("audit.finding.detectedBy")}</dt>
            <dd>{t(`audit.detectedBy.${finding.detected_by}`)}</dd>
          </div>
          <div>
            <dt>{t("audit.finding.confidence")}</dt>
            {/* The contract's own fraction, not a percentage of certainty: the schema is
                explicit that confidence never promotes a claim's standing. */}
            <dd>{finding.confidence.toFixed(2)}</dd>
          </div>
          <div>
            <dt>{t("audit.finding.detectedAt")}</dt>
            <dd>{formatDateTime(locale, finding.detected_at)}</dd>
          </div>
          {claimIds.length > 0 ? (
            <div>
              <dt>{t("audit.finding.claims")}</dt>
              {/* The count, not the ids: `claim_ids` exists so a reviewer can see whether the
                  finding rests on extracted or inferred ground, and nothing on this surface
                  resolves a claim id to a claim yet. */}
              <dd>{String(claimIds.length)}</dd>
            </div>
          ) : null}
        </dl>

        {finding.requires_human_review === true ? (
          <p className="note note--warn">{t("audit.finding.reviewRequired")}</p>
        ) : null}
      </div>
    </article>
  );
}

/**
 * The audit's own account of itself.
 *
 * This is the panel that makes the surface honest. `findings: []` with `checks_run: 0` is **not
 * a clean audit** — it is an audit that did not happen, and the schema requires both counters
 * precisely so a reader can tell those apart. A page that rendered an empty list as "no problems
 * found" would turn a non-event into a clean bill of health.
 *
 * `checks_skipped` is disclosed for the same reason: a skipped check is never counted as passed.
 */
export function AuditSummary({
  summary,
  requiresHumanReview,
  findingCount,
  t,
}: {
  summary: AuditorOutput["summary"] | undefined;
  requiresHumanReview: boolean;
  findingCount: number;
  t: Translate;
}) {
  const checksRun = typeof summary?.checks_run === "number" ? summary.checks_run : 0;
  const skipped = typeof summary?.checks_skipped === "number" ? summary.checks_skipped : 0;
  const didNotRun = checksRun === 0;

  const counts: readonly (readonly [string, number | undefined])[] = [
    ["critical", summary?.critical],
    ["high", summary?.high],
    ["medium", summary?.medium],
    ["low", summary?.low],
    ["info", summary?.info],
  ];

  return (
    <section className="panel stack-tight" aria-labelledby="audit-summary-title">
      <div className="section-head">
        <h2 id="audit-summary-title">{t("audit.summary.title")}</h2>
      </div>

      {didNotRun ? (
        // The whole reason this surface consumes `AuditorOutput` and not a bare `Finding[]`.
        <p className="blocked">{t("audit.summary.didNotRun")}</p>
      ) : null}

      <dl className="audit-counters">
        <div>
          <dt>{t("audit.summary.checksRun")}</dt>
          <dd>{String(checksRun)}</dd>
        </div>
        <div>
          <dt>{t("audit.summary.checksSkipped")}</dt>
          <dd>{String(skipped)}</dd>
        </div>
        <div>
          <dt>{t("audit.summary.findings")}</dt>
          <dd>{String(findingCount)}</dd>
        </div>
        {typeof summary?.claims_without_support === "number" ? (
          <div>
            <dt>{t("audit.summary.claimsWithoutSupport")}</dt>
            <dd>{String(summary.claims_without_support)}</dd>
          </div>
        ) : null}
      </dl>

      {counts.some(([, value]) => typeof value === "number") ? (
        <dl className="audit-counters audit-counters--severity">
          {counts.map(([level, value]) =>
            typeof value === "number" ? (
              <div key={level} data-severity={level}>
                <dt>{t(`audit.severity.${level}`)}</dt>
                <dd>{String(value)}</dd>
              </div>
            ) : null,
          )}
        </dl>
      ) : null}

      {skipped > 0 ? <p className="note note--warn">{t("audit.summary.skippedNote")}</p> : null}

      {requiresHumanReview ? (
        <p className="note note--warn">{t("audit.summary.reviewRequired")}</p>
      ) : null}

      {/* Nothing on this surface closes a finding. Said once, here, rather than left to be
          inferred from an absence of buttons: the schema needs a review record to leave the open
          states and no endpoint writes one, so the control would be a lie if it existed. */}
      <p className="muted">{t("audit.summary.noActions")}</p>

      {/* Keeps the support vocabulary visible: a finding rests on claims, and the three-way
          split is what a reviewer walks back through on the Analysis Center. */}
      <p className="subtle">
        {t("audit.summary.supportVocabulary", {
          values: CLAIM_SUPPORT_VALUES.map((value) => t(`analysis.support.${value}`)).join(" · "),
        })}
      </p>
    </section>
  );
}
