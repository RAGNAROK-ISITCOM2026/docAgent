import Link from "next/link";
import type { Job, Run } from "@/lib/contracts";
import { formatDateTime } from "@/lib/format";
import type { Translate } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

/**
 * One row: the job this tenant owns, plus the run it produced when that run's state was
 * readable. `run` is `null` when the per-run read failed, and the row is still rendered — a run
 * you cannot see is a worse outcome than one you cannot classify.
 */
export type QueueRow = {
  readonly job: Job;
  readonly runId: string;
  readonly run: Run | null;
};

/**
 * The queue list. A server component: it renders rows and owns no state, and the decision itself
 * lives on `/review/[runId]` where the report and its citations are.
 *
 * Job state and run state are two columns rather than one, because they are two different enums
 * and the interesting row is the one where they disagree: a *succeeded* job whose run is still
 * *awaiting_review* is precisely what a reviewer is looking for. Collapsing them would hide it.
 */
export function QueueTable({
  rows,
  caption,
  locale,
  t,
}: {
  rows: readonly QueueRow[];
  caption: string;
  locale: Locale;
  t: Translate;
}) {
  return (
    <div className="table-scroll">
      <table>
        <caption className="muted">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">{t("review.queue.column.run")}</th>
            <th scope="col">{t("review.queue.column.job")}</th>
            <th scope="col">{t("review.queue.column.state")}</th>
            <th scope="col">{t("review.queue.column.created")}</th>
            <th scope="col">{t("review.queue.column.action")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ job, runId, run }) => (
            <tr key={job.job_id}>
              <th scope="row" className="nowrap">
                <code>{runId}</code>
              </th>
              <td className="nowrap">
                {/* State is carried by the word; the glyph colour only repeats it. */}
                <span className="state-text" data-state={job.state}>
                  {t(`job.state.${job.state}`)}
                </span>
              </td>
              <td className="nowrap">
                {run === null ? (
                  <span className="muted">{t("review.queue.state.unreadable")}</span>
                ) : (
                  <span className="state-text" data-state={run.state}>
                    {t(`run.state.${run.state}`)}
                  </span>
                )}
              </td>
              <td className="nowrap">{formatDateTime(locale, job.created_at)}</td>
              <td>
                <Link className="ref-link" href={`/review/${encodeURIComponent(runId)}`}>
                  {t("review.queue.open")}
                </Link>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
