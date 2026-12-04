import { DocumentText } from "@/components/DocumentText";
import type { Translate } from "@/lib/i18n/client";
import type { Direction, Locale } from "@/lib/i18n/config";
import { formatDateOnly, formatDateTime } from "@/lib/format";
// The shape `GET /documents/{id}/analysis` actually serves. Its nullable `statement`/`value`
// are document-derived and go through the sanitising renderer, never into markup.
import type { AnalysisClaim as Claim } from "@/lib/contracts";
import type { ClaimGroup, CoverageAudit } from "@/lib/analysis/claims";

/**
 * Claims, in the marginalia layout: the value and its sentence in the measure, its apparatus —
 * support, provenance, confidence, who produced it — in the margin beside it.
 *
 * The rule the whole component is arranged around: **an inferred claim may never be rendered as
 * extracted, and a missing one may carry neither a value nor a statement.** `support` is
 * therefore not a badge tucked at the end; it is the first thing in the margin, it carries a
 * shape as well as a word, and an inferred claim prints the basis it rests on beside it.
 */

/** Support as a word with a glyph. Three shapes, so the distinction prints and survives
 *  greyscale: a quotation mark for what is in the text, an arrow for a derivation, an empty
 *  bracket pair for something looked for and not found. */
const SUPPORT_GLYPH: Record<Claim["support"], string> = {
  extracted: "M5 4v3H3V4zM11 4v3H9V4z",
  inferred: "M3 8h8M8 5l3 3-3 3",
  missing: "M5 3H3v10h2M11 3h2v10h-2",
};

function SupportMark({ support, t }: { support: Claim["support"]; t: Translate }) {
  return (
    <span className="support" data-support={support}>
      <svg
        className="support__glyph"
        viewBox="0 0 16 16"
        fill={support === "extracted" ? "currentColor" : "none"}
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        focusable="false"
      >
        <path d={SUPPORT_GLYPH[support]} />
      </svg>
      {t(`analysis.support.${support}`)}
    </span>
  );
}

/** The claim's normalised value, as a value — tabular, and isolated from the chrome. */
function ClaimValue({ claim, locale }: { claim: Claim; locale: Locale }) {
  const value = claim.value;
  // The schema forbids a value on a missing claim; the renderer refuses one too.
  if (claim.support === "missing") return null;
  if (value === undefined || value === null) return null;

  if (typeof value === "boolean") {
    // From the contract's own boolean, not translated into a yes/no that would read as a
    // judgement about the document rather than a field it carries.
    return <span className="claim__value">{String(value)}</span>;
  }

  // A date-only value is formatted without a time, because it carries none. Showing
  // `2027-06-30` as "Jun 30, 2027, 1:00 AM" would put an hour on screen that the document never
  // stated — precision the analyser did not claim. A value that does carry a time keeps it.
  const text =
    typeof value === "number"
      ? new Intl.NumberFormat(locale).format(value)
      : /^\d{4}-\d{2}-\d{2}$/.test(value)
        ? formatDateOnly(locale, value) || value
        : /^\d{4}-\d{2}-\d{2}[T ]/.test(value)
          ? formatDateTime(locale, value) || value
          : value;

  return (
    <span className="claim__value">
      {/* A value is document-derived, so it is isolated: a right-to-left value must not reorder
          the unit or the label beside it. */}
      <bdi className="dga-untrusted-text" dir="auto">
        {text}
      </bdi>
      {typeof claim.unit === "string" && claim.unit.length > 0 ? (
        <span className="claim__unit">
          <bdi dir="auto">{claim.unit}</bdi>
        </span>
      ) : null}
    </span>
  );
}

export function ClaimRow({
  claim,
  locale,
  dir,
  t,
}: {
  claim: Claim;
  locale: Locale;
  dir: Direction;
  t: Translate;
}) {
  const citations = Array.isArray(claim.citations) ? claim.citations : [];
  const premises = Array.isArray(claim.premise_claim_ids) ? claim.premise_claim_ids : [];

  return (
    <article className="claim" aria-labelledby={`claim-${claim.claim_id}`}>
      <div className="claim__main">
        {/* `field_key` is a key, not prose: set as a machine reference so it is never mistaken
            for a sentence the document contains. */}
        <p className="claim__key" id={`claim-${claim.claim_id}`}>
          <code>{claim.field_key}</code>
        </p>
        <ClaimValue claim={claim} locale={locale} />
        {/* Document-derived prose: escaped, bidi-isolated, capped, never logged. A missing claim
            has no statement by contract, so nothing renders for one. */}
        {claim.support === "missing" ? null : (
          // `?? null` rather than passing `undefined`: the project sets
          // `exactOptionalPropertyTypes`, and `null` is `DocumentText`'s own "no language known"
          // value, which falls back to the interface direction instead of `dir="auto"`.
          <DocumentText
            value={claim.statement}
            language={claim.language ?? null}
            fallbackDir={dir}
          />
        )}

        {claim.support === "missing" ? (
          <p className="claim__missing">
            {typeof claim.missing_reason === "string"
              ? t(`analysis.missing.${claim.missing_reason}`)
              : t("analysis.missing.unstated")}
          </p>
        ) : null}
      </div>

      <div className="claim__apparatus apparatus">
        <SupportMark support={claim.support} t={t} />

        {claim.support === "inferred" ? (
          // An inference names what it rests on, or says that it does not. `inference_basis` is
          // a key by contract — "a key, not prose, so it can be audited and translated" — so an
          // unknown one shows as a reference and is never printed as an explanation.
          <span className="claim__basis">
            {typeof claim.inference_basis === "string" && claim.inference_basis.length > 0 ? (
              <code>{claim.inference_basis}</code>
            ) : (
              t("analysis.inference.noBasis")
            )}
            {premises.length > 0 ? (
              <span className="subtle">
                {" "}
                {t("analysis.inference.premises", { count: String(premises.length) })}
              </span>
            ) : null}
          </span>
        ) : null}

        {/* Provenance down to page and block. For a `missing` claim these are the places that
            were searched, which is what makes a negative claim falsifiable — so the label
            changes rather than the list being hidden. */}
        <span className="apparatus-ref">
          {claim.support === "missing"
            ? t("analysis.citations.searched")
            : t("analysis.citations.sources")}
        </span>
        {citations.length === 0 ? (
          <span className="claim__uncited">{t("analysis.citations.none")}</span>
        ) : (
          <ul className="finding-cites">
            {citations.map((provenance) => (
              <li
                key={`${provenance.version_id}:${provenance.page_number}:${provenance.block_id}`}
                className="citation-print"
                data-page={String(provenance.page_number)}
                data-block={provenance.block_id}
              >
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

        <span className="apparatus-ref">
          {t("analysis.claim.confidence", { value: claim.confidence.toFixed(2) })}
        </span>
        <span className="apparatus-ref">{t(`analysis.producedBy.${claim.produced_by}`)}</span>
        {/* The Verifier's verdict, when there is one. It may demote a claim and may never
            rewrite `support`, so it sits beside the support mark, not instead of it. */}
        {typeof claim.verification === "string" ? (
          <span className="claim__verification" data-verification={claim.verification}>
            {t(`analysis.verification.${claim.verification}`)}
          </span>
        ) : null}
      </div>
    </article>
  );
}

export function ClaimGroupPanel({
  group,
  claims,
  locale,
  dir,
  t,
}: {
  group: ClaimGroup;
  claims: readonly Claim[];
  locale: Locale;
  dir: Direction;
  t: Translate;
}) {
  return (
    <section className="stack-tight" aria-labelledby={`claims-${group}`}>
      <div className="section-head">
        <h2 id={`claims-${group}`}>{t(`analysis.group.${group}`)}</h2>
        <span className="num">{String(claims.length)}</span>
      </div>
      <p className="muted">{t(`analysis.group.${group}.lead`)}</p>
      <div className="claims">
        {claims.map((claim) => (
          <ClaimRow key={claim.claim_id} claim={claim} locale={locale} dir={dir} t={t} />
        ))}
      </div>
    </section>
  );
}

/**
 * Coverage, reconciled.
 *
 * The schema puts it plainly: a requested field key appearing in neither the claims nor the
 * counters is a silent omission, and the `coverage` block exists to make it visible. So this
 * panel prints the *subtraction*, not just the four numbers — `unaccounted` is the figure nobody
 * would work out for themselves from a row of counters.
 *
 * `pages_needing_review` gets the same prominence: a claim drawn from a doubtful OCR page is
 * never reported as certain, so the count of such pages qualifies everything above it.
 */
export function CoveragePanel({
  coverage,
  language,
  claimCount,
  t,
}: {
  coverage: CoverageAudit;
  language: string | null;
  claimCount: number;
  t: Translate;
}) {
  return (
    <section className="panel stack-tight" aria-labelledby="analysis-coverage-title">
      <div className="section-head">
        <h2 id="analysis-coverage-title">{t("analysis.coverage.title")}</h2>
      </div>

      {coverage.unaccounted > 0 ? (
        // The silent omission, stated. This is the panel's reason for existing.
        <p className="blocked">
          {t("analysis.coverage.unaccounted", {
            count: String(coverage.unaccounted),
            requested: String(coverage.requested),
          })}
        </p>
      ) : null}
      {coverage.unaccounted < 0 ? (
        <p className="note note--warn">
          {t("analysis.coverage.overAccounted", { count: String(-coverage.unaccounted) })}
        </p>
      ) : null}

      <dl className="audit-counters">
        <div>
          <dt>{t("analysis.coverage.requested")}</dt>
          <dd>{String(coverage.requested)}</dd>
        </div>
        <div>
          <dt>{t("analysis.support.extracted")}</dt>
          <dd>{String(coverage.extracted)}</dd>
        </div>
        <div>
          <dt>{t("analysis.support.inferred")}</dt>
          <dd>{String(coverage.inferred)}</dd>
        </div>
        <div>
          <dt>{t("analysis.support.missing")}</dt>
          <dd>{String(coverage.missing)}</dd>
        </div>
        <div>
          <dt>{t("analysis.coverage.claims")}</dt>
          <dd>{String(claimCount)}</dd>
        </div>
        {coverage.pagesExamined === null ? null : (
          <div>
            <dt>{t("analysis.coverage.pagesExamined")}</dt>
            <dd>{String(coverage.pagesExamined)}</dd>
          </div>
        )}
        {coverage.pagesNeedingReview === null ? null : (
          <div>
            <dt>{t("analysis.coverage.pagesNeedingReview")}</dt>
            <dd>{String(coverage.pagesNeedingReview)}</dd>
          </div>
        )}
      </dl>

      {coverage.pagesNeedingReview !== null && coverage.pagesNeedingReview > 0 ? (
        <p className="note note--warn">{t("analysis.coverage.doubtfulPages")}</p>
      ) : null}

      {language === null ? null : (
        <p className="subtle">{t("analysis.coverage.language", { language })}</p>
      )}

      {/* Said once, here: this surface reads a recorded analysis and cannot start one. */}
      <p className="muted">{t("analysis.coverage.readOnly")}</p>
    </section>
  );
}
