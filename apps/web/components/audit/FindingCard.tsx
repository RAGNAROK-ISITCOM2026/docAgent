import { DocumentText } from "@/components/DocumentText";
import { SeverityBadge, StatusBadge } from "@/components/audit/Severity";
import { formatDateTime } from "@/lib/format";
import type { Translate } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";
import {
  CLAIM_SUPPORT_VALUES,
  type Finding,
  type FindingCounts,
} from "@/lib/contracts";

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
 * The counters `GET /runs/{run_id}/findings` returns (`FindingPage.counts`,
 * `services/api/app/jobs/schemas.py`).
 *
 * The endpoint reports what was RECORDED for the run, not which checks ran, so an empty list is
 * worded as "nothing recorded" and never as a clean audit. Open and closed are shown side by side
 * because a closed finding needs a review record, and a reader should see how many still wait.
 */
export function AuditSummary({
  counts,
  requiresHumanReview,
  t,
}: {
  // Every counter present: the page fills absent ones with 0 after its shape check.
  counts: Required<FindingCounts>;
  requiresHumanReview: boolean;
  t: Translate;
}) {
  const severities: readonly (readonly [string, number])[] = [
    ["critical", counts.critical],
    ["high", counts.high],
    ["medium", counts.medium],
    ["low", counts.low],
    ["info", counts.info],
  ];

  return (
    <section className="panel stack-tight" aria-labelledby="audit-summary-title">
      <div className="section-head">
        <h2 id="audit-summary-title">{t("audit.summary.title")}</h2>
      </div>

      <dl className="audit-counters">
        <div>
          <dt>{t("audit.summary.findings")}</dt>
          <dd>{String(counts.total)}</dd>
        </div>
        <div>
          <dt>{t("audit.summary.open")}</dt>
          <dd>{String(counts.open)}</dd>
        </div>
        <div>
          <dt>{t("audit.summary.closed")}</dt>
          <dd>{String(counts.closed)}</dd>
        </div>
      </dl>

      {counts.total > 0 ? (
        <dl className="audit-counters audit-counters--severity">
          {severities.map(([level, value]) => (
            <div key={level} data-severity={level}>
              <dt>{t(`audit.severity.${level}`)}</dt>
              <dd>{String(value)}</dd>
            </div>
          ))}
        </dl>
      ) : null}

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
