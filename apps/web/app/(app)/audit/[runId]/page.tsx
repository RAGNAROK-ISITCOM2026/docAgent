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
  type AuditorOutput,
  type Finding,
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
 * **The endpoint is not in `api-v1.yaml` yet.** I1 is building `GET /runs/{run_id}/findings`, and
 * `schemas/finding.json` + `agents/auditor.out.json` are already published, so this surface is
 * built against the contract shape rather than waiting — and it is explicit about the state it is
 * in. A 404 renders a *named* disclosure saying the endpoint is unpublished, deliberately not the
 * generic `error.not_found`: "no such endpoint" and "this run has no findings" are different
 * facts, and a surface that conflated them would report a clean audit where there was none.
 *
 * Nothing here closes, acknowledges or dismisses a finding. The schema requires a
 * `review_record_id` to leave the open states — "an agent never closes its own finding" — and no
 * endpoint writes one. A control that appeared to resolve a finding without recording it would be
 * worse than its absence.
 */
export const dynamic = "force-dynamic";

/** Opaque run id, per ADR 0019: validated for shape and length, nothing parsed out of it. */
const RUN_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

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
    read<AuditorOutput>(session, `/runs/${encodeURIComponent(runId)}/findings`),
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
    // A 404 here means the path does not exist upstream — the run itself read fine above — so it
    // is named as that rather than as "nothing found". See the docblock.
    const unpublished = audit.error.status === 404;
    return (
      <div className="stack">
        {head}
        {unpublished ? (
          <div className="gap stack-tight">
            <div className="section-head">
              <h3>{t("audit.unpublished.title")}</h3>
            </div>
            <p>{t("audit.unpublished.body")}</p>
            <p className="muted">{t("audit.unpublished.built")}</p>
          </div>
        ) : (
          <ErrorPanel error={audit.error} t={t} />
        )}
      </div>
    );
  }

  const raw = Array.isArray(audit.data?.findings) ? audit.data.findings : [];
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
        summary={audit.data?.summary}
        requiresHumanReview={audit.data?.requires_human_review === true}
        findingCount={findings.length}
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
          // Worded from the counters, never as "no problems found": `AuditSummary` has already
          // said whether any check ran, and this echoes that rather than overriding it.
          <EmptyPanel
            title={t("audit.findings.none.title")}
            body={
              audit.data?.summary?.checks_run === 0
                ? t("audit.findings.none.didNotRun")
                : t("audit.findings.none.body")
            }
          />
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
