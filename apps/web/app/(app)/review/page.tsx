import { notFound } from "next/navigation";
import { EmptyPanel, ErrorPanel } from "@/components/Panels";
import { QueueTable, type QueueRow } from "@/components/review/QueueTable";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";
import type { Job, JobPage, Run } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/** `Limit` is capped at 100 upstream; one page is enough to decide from and bounds the work. */
const PAGE_LIMIT = 50;

/**
 * How many run states this page will resolve.
 *
 * There is no queue endpoint: `api-v1.yaml` publishes `GET /jobs` (which takes no filter) and
 * `GET /runs/{run_id}`, so "which runs await a decision" can only be answered by reading each
 * run. That is N+1 by construction, so it is bounded rather than unbounded, and the surface
 * discloses when it truncated instead of presenting a partial list as the whole queue.
 *
 * The honest fix is an endpoint — logged in handoff.md under W6.
 */
const MAX_RUN_READS = 20;

/**
 * Review Queue.
 *
 * Two things this page deliberately does not offer, because no endpoint backs either:
 *
 *  - **Reviewer assignment.** Nothing assigns a run to a named reviewer. A control that appeared
 *    to assign without recording it would be worse than its absence, so the absence is stated.
 *  - **The approval journal.** The API records every decision but publishes no way to read one
 *    back. The page shows each run's current state and says why there is no history.
 */
export default async function ReviewQueuePage() {
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  const viewer = await serverViewer();

  const jobs = await read<JobPage>(
    session,
    "/jobs",
    new URLSearchParams({ limit: String(PAGE_LIMIT) }),
  );

  if (!jobs.ok) {
    return (
      <div className="stack">
        <div className="page-head motion-rise">
          <h1>{t("review.queue.title")}</h1>
          <p className="page-lead">{t("review.queue.lead")}</p>
        </div>
        <ErrorPanel error={jobs.error} t={t} />
      </div>
    );
  }

  // An agent job that produced a run is the only kind that can need a decision: an OCR, export
  // or privacy job has no report to review, so filtering here hides nothing a reviewer wants.
  const agentJobs = (jobs.data?.items ?? []).filter(
    (job: Job): job is Job & { run_id: string } =>
      job.kind === "agent" && typeof job.run_id === "string" && job.run_id.length > 0,
  );

  const resolved = agentJobs.slice(0, MAX_RUN_READS);
  const runs = await Promise.all(
    resolved.map((job) => read<Run>(session, `/runs/${encodeURIComponent(job.run_id)}`)),
  );

  const rows: QueueRow[] = resolved.map((job, index) => {
    const result = runs[index];
    return {
      job,
      runId: job.run_id,
      // A failed read is `null`, never a guessed state. The row still appears.
      run: result !== undefined && result.ok ? (result.data ?? null) : null,
    };
  });

  const awaiting = rows.filter((row) => row.run?.state === "awaiting_review");
  const others = rows.filter((row) => row.run?.state !== "awaiting_review");
  const truncated = agentJobs.length > resolved.length;

  return (
    <div className="stack">
      <div className="page-head motion-rise">
        <h1>{t("review.queue.title")}</h1>
        <p className="page-lead">{t("review.queue.lead")}</p>
      </div>

      {/* An affordance note, not a gate: a reader may open a run and read its report, and the
          API refuses the decision itself regardless of what this page shows. */}
      {viewer?.can.review !== true ? <p className="note">{t("review.queue.reviewer.only")}</p> : null}

      <section className="panel stack" aria-labelledby="queue-awaiting-title">
        <div className="section-head">
          <h2 id="queue-awaiting-title">{t("review.queue.awaiting.title")}</h2>
          <span className="num">{String(awaiting.length)}</span>
        </div>
        {agentJobs.length === 0 ? (
          <EmptyPanel title={t("review.queue.none.title")} body={t("review.queue.none.body")} />
        ) : awaiting.length === 0 ? (
          // An empty queue is an answer, not a loading state, and it says so.
          <EmptyPanel title={t("review.queue.empty.title")} body={t("review.queue.empty.body")} />
        ) : (
          <QueueTable
            rows={awaiting}
            caption={t("review.queue.awaiting.title")}
            locale={locale}
            t={t}
          />
        )}
      </section>

      {others.length > 0 ? (
        <section className="panel stack" aria-labelledby="queue-others-title">
          <div className="section-head">
            <h2 id="queue-others-title">{t("review.queue.other.title")}</h2>
            <span className="num">{String(others.length)}</span>
          </div>
          <p className="page-lead">{t("review.queue.other.lead")}</p>
          <QueueTable
            rows={others}
            caption={t("review.queue.other.title")}
            locale={locale}
            t={t}
          />
        </section>
      ) : null}

      {/* These are disclosures, not placeholders: the surface is smaller than the spec because
          the contract is, and naming the missing part is the useful answer. */}
      {truncated ? (
        <p className="note note--warn">
          {t("review.queue.truncated", { count: String(resolved.length) })}
        </p>
      ) : null}

      <div className="panel panel--sunken stack-tight">
        <h2>{t("review.queue.assignment.title")}</h2>
        <p className="muted">{t("review.queue.assignment.body")}</p>
        <h2>{t("review.queue.journal.title")}</h2>
        <p className="muted">{t("review.queue.journal.body")}</p>
      </div>
    </div>
  );
}
