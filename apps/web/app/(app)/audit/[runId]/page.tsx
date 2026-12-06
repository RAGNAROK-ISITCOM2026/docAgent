import Link from "next/link";
import { notFound } from "next/navigation";
import { EmptyPanel, ErrorPanel } from "@/components/Panels";
import { AuditSummary, FindingCard } from "@/components/audit/FindingCard";
import { severityRank } from "@/components/audit/Severity";
import { read, serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import { directionOf } from "@/lib/i18n/config";
import {
  FINDING_SEVERITY_VALUES,
  type Finding,
  type FindingCounts,
  type FindingPage,
  type Run,
} from "@/lib/contracts";

/**
 * Audit Center.
 *
 * Findings for one run, each with its evidence, its severity and its resolution state.
 * Run-scoped rather than document-scoped because that is what the endpoint is: an audit is
 * something a run did, and the same document audited twice has two results that must not be
 * merged into one verdict.
 *
 * Reads `GET /runs/{run_id}/findings`, served by `services/api/app/jobs/findings.py` as
 * `FindingPage { run_id, items, counts, requires_human_review }` (api-v1.yaml 1.4.0). The payload is
 * still shape-checked item by item: the types say what should arrive, the checks decide what
 * renders. A 404 is the API's ordinary not-found (unknown or unreadable run).
 *
 * Nothing here closes, acknowledges or dismisses a finding. The schema requires a
 * `review_record_id` to leave the open states — "an agent never closes its own finding" — and no
 * endpoint writes one. A control that appeared to resolve a finding without recording it would be
 * worse than its absence.
 */
export const dynamic = "force-dynamic";

/** Opaque run id, per ADR 0019: validated for shape and length, nothing parsed out of it. */
const RUN_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

const COUNT_KEYS = ["total", "open", "closed", "info", "low", "medium", "high", "critical"] as const;

/** Counters are rendered as numbers, so anything that is not a non-negative integer reads 0. */
function toCounts(value: unknown): Required<FindingCounts> {
  const source = typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
  const out = {} as Record<(typeof COUNT_KEYS)[number], number>;
  for (const key of COUNT_KEYS) {
    const raw = source[key];
    out[key] = typeof raw === "number" && Number.isInteger(raw) && raw >= 0 ? raw : 0;
  }
  return out;
}

/**
 * Shape check at the trust boundary. The producing route is still in flight upstream, so a
 * payload that is not what the schema declares is dropped rather than rendered as a
 * half-finding — and the count of dropped items is disclosed, because a silently shorter list of
 * problems is exactly the failure this surface exists to prevent.
 */
function isFinding(value: unknown): value is Finding {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  return (
    typeof candidate["finding_id"] === "string" &&
    typeof candidate["type"] === "string" &&
    typeof candidate["severity"] === "string" &&
    typeof candidate["status"] === "string" &&
    typeof candidate["summary_key"] === "string" &&
    typeof candidate["confidence"] === "number" &&
    typeof candidate["detected_by"] === "string" &&
    Array.isArray(candidate["evidence"])
  );
}

export default async function AuditPage({
  params,
  searchParams,
}: {
  params: Promise<{ runId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { runId } = await params;
  const query = await searchParams;
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  if (!RUN_ID.test(runId)) notFound();

  // A severity filter, validated against the contract enum so the value can only ever be one of
  // five known words and never reaches an upstream path.
  const rawSeverity = query["severity"];
  const severityFilter =
    typeof rawSeverity === "string" &&
    (FINDING_SEVERITY_VALUES as readonly string[]).includes(rawSeverity)
      ? rawSeverity
      : null;

  const [run, audit] = await Promise.all([
    read<Run>(session, `/runs/${encodeURIComponent(runId)}`),
    read<FindingPage>(session, `/runs/${encodeURIComponent(runId)}/findings`),
  ]);

  const head = (
    <div className="page-head motion-rise">
      <p className="page-eyebrow">
        <Link className="ref-link" href={`/review/${encodeURIComponent(runId)}`}>
          {t("audit.backToReview")}
        </Link>
      </p>
      <h1>{t("audit.title")}</h1>
      <p className="page-lead">{t("audit.lead")}</p>
      {run.ok ? (
        <div className="meta-row">
          <span className="meta-item">
            <span className="meta-label">{t("audit.run")}</span>
            <span className="meta-value state-text" data-state={run.data.state}>
              {t(`run.state.${run.data.state}`)}
            </span>
          </span>
        </div>
      ) : null}
    </div>
  );

  if (!audit.ok) {
    if (audit.error.status === 404 && !run.ok) notFound();
    return (
      <div className="stack">
        {head}
        <ErrorPanel error={audit.error} t={t} />
      </div>
    );
  }

  const raw: unknown[] = Array.isArray(audit.data?.items) ? audit.data.items : [];
  const counts = toCounts(audit.data?.counts);
  const findings = raw.filter(isFinding);
  const malformed = raw.length - findings.length;

  const shown =
    severityFilter === null
      ? findings
      : findings.filter((finding) => finding.severity === severityFilter);

  // Most serious first, then most recent. A reviewer reads top-down and the top has to be the
  // thing that matters most; `severityRank` sorts an unrecognised severity to the top, not away.
  const ordered = [...shown].sort((a, b) => {
    const bySeverity = severityRank(b.severity) - severityRank(a.severity);
    if (bySeverity !== 0) return bySeverity;
    return String(b.detected_at).localeCompare(String(a.detected_at));
  });

  const present = new Set(findings.map((finding) => finding.severity));

  return (
    <div className="stack">
      {head}

      <AuditSummary
        counts={counts}
        requiresHumanReview={audit.data?.requires_human_review === true}
        t={t}
      />

      {malformed > 0 ? (
        <p className="note note--warn">{t("audit.malformed", { count: String(malformed) })}</p>
      ) : null}

      {/* Severity filter as links, not a client control: this page ships no JavaScript, and a
          filter that lives in the URL is one a reviewer can send to a colleague. */}
      {findings.length > 0 ? (
        <nav className="audit-filter" aria-label={t("audit.filter.label")}>
          <Link
            className="chip-link"
            href={`/audit/${encodeURIComponent(runId)}`}
            {...(severityFilter === null ? { "aria-current": "page" as const } : {})}
          >
            {t("audit.filter.all", { count: String(findings.length) })}
          </Link>
          {[...FINDING_SEVERITY_VALUES]
            .reverse()
            .filter((level) => present.has(level))
            .map((level) => (
              <Link
                className="chip-link"
                key={level}
                href={`/audit/${encodeURIComponent(runId)}?severity=${level}`}
                {...(severityFilter === level ? { "aria-current": "page" as const } : {})}
                data-severity={level}
              >
                {t(`audit.severity.${level}`)}{" "}
                <span className="num">
                  {String(findings.filter((finding) => finding.severity === level).length)}
                </span>
              </Link>
            ))}
        </nav>
      ) : null}

      <section className="stack-tight" aria-labelledby="audit-findings-title">
        <div className="section-head">
          <h2 id="audit-findings-title">{t("audit.findings.title")}</h2>
          <span className="num">{String(ordered.length)}</span>
        </div>

        {findings.length === 0 ? (
          // "Nothing recorded", never "no problems found": the endpoint reports what the run
          // stored, not a verdict on the document.
          <EmptyPanel title={t("audit.findings.none.title")} body={t("audit.findings.none.body")} />
        ) : ordered.length === 0 ? (
          <EmptyPanel
            title={t("audit.findings.filtered.title")}
            body={t("audit.findings.filtered.body")}
          />
        ) : (
          <div className="findings">
            {ordered.map((finding, index) => (
              <FindingCard
                key={finding.finding_id}
                finding={finding}
                locale={locale}
                dir={directionOf(locale)}
                t={t}
                index={index}
              />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
