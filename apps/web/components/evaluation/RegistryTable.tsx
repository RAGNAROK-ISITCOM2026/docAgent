import Link from "next/link";
import { StateBadge } from "@/components/evaluation/StateBadge";
import type { Translate } from "@/lib/i18n/client";
import type { Baseline } from "@/lib/evaluation/baselines";

/**
 * Every file in the baseline registry, with its state and its headline value.
 *
 * The whole registry, not the measured part of it: this table is the honest answer to "what do
 * we actually know about this system's quality", and its answer is mostly `unmeasured`. A
 * dashboard that listed only the rows with a number would show two rows and read as complete.
 *
 * `headline` is printed verbatim, which is why the `unmeasured` rows literally say the word.
 */
export function RegistryTable({
  baselines,
  caption,
  t,
}: {
  baselines: readonly Baseline[];
  caption: string;
  t: Translate;
}) {
  return (
    <div className="table-scroll">
      <table>
        <caption className="eval-table__caption">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">{t("evaluation.column.metric")}</th>
            <th scope="col">{t("evaluation.column.state")}</th>
            <th scope="col">{t("evaluation.column.value")}</th>
            <th scope="col">{t("evaluation.column.threshold")}</th>
            <th scope="col">{t("evaluation.column.date")}</th>
          </tr>
        </thead>
        <tbody>
          {baselines.map((baseline) => (
            <tr key={baseline.id}>
              <th scope="row">
                <Link className="ref-link" href={`/evaluation/${baseline.id}`}>
                  {baseline.title}
                </Link>
              </th>
              <td>
                <StateBadge state={baseline.state} t={t} />
              </td>
              <td className="eval-value-cell">{baseline.headline}</td>
              {/* A threshold the file does not state is left blank, never shown as 0 or "none":
                  "no threshold" and "a threshold of zero" are opposite claims. */}
              <td className="eval-value-cell">{baseline.threshold ?? ""}</td>
              <td className="nowrap">{baseline.measurementDate ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
