import type { CSSProperties } from "react";
import { EmptyPanel } from "@/components/Panels";
import type { ModelEntry } from "@/lib/contracts";
import { formatInteger } from "@/lib/format";
import type { Translate } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

const stagger = (i: number) => ({ "--i": i }) as CSSProperties;

/**
 * The model registry, read-only.
 *
 * Governance gets its own columns rather than a tooltip, because region, retention and whether a
 * provider trains on what it is sent are the facts that decide whether a model may be used at
 * all. An undeclared value renders as "not declared" and never as a blank cell — a blank reads as
 * "no retention" when what it actually means is "nobody wrote it down".
 *
 * A server component: it renders data and holds no state. The registry carries no credential and
 * cannot — `ModelEntry` is `additionalProperties: false` over identifiers, limits and governance.
 */
export function ModelRegistry({
  entries,
  locale,
  t,
}: {
  entries: readonly ModelEntry[];
  locale: Locale;
  t: Translate;
}) {
  return (
    <section
      className="panel stack motion-rise"
      style={stagger(2)}
      aria-labelledby="admin-models-title"
    >
      <div className="section-head">
        <h2 id="admin-models-title">{t("admin.models.title")}</h2>
        <span className="num">{String(entries.length)}</span>
      </div>
      <p className="page-lead">{t("admin.models.lead")}</p>

      {entries.length === 0 ? (
        <EmptyPanel title={t("admin.models.empty.title")} body={t("admin.models.empty.body")} />
      ) : (
        <div className="table-scroll">
          <table>
            <caption className="muted">{t("admin.models.title")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("admin.models.column.model")}</th>
                <th scope="col">{t("admin.models.column.provider")}</th>
                <th scope="col">{t("admin.models.column.version")}</th>
                <th scope="col">{t("admin.models.column.custody")}</th>
                <th scope="col">{t("admin.models.column.context")}</th>
                <th scope="col">{t("admin.models.column.output")}</th>
                <th scope="col">{t("admin.models.column.region")}</th>
                <th scope="col">{t("admin.models.column.retention")}</th>
                <th scope="col">{t("admin.models.column.training")}</th>
                <th scope="col">{t("admin.models.column.tasks")}</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry) => {
                const governance = entry.governance;
                const retention = governance?.retention_days;
                const trains = governance?.trains_on_data;
                return (
                  <tr key={`${entry.provider_id}/${entry.model_id}/${entry.version}`}>
                    <th scope="row" className="nowrap">
                      <code>{entry.model_id}</code>
                    </th>
                    <td className="nowrap">
                      <code>{entry.provider_id}</code>
                    </td>
                    <td className="nowrap">
                      <code>{entry.version}</code>
                    </td>
                    <td className="nowrap">
                      {entry.is_local
                        ? t("admin.models.custody.local")
                        : t("admin.models.custody.remote")}
                    </td>
                    <td className="num nowrap">
                      {t("admin.models.tokens", {
                        count: formatInteger(locale, entry.context_length),
                      })}
                    </td>
                    <td className="num nowrap">
                      {t("admin.models.tokens", {
                        count: formatInteger(locale, entry.max_output_tokens),
                      })}
                    </td>
                    <td className="nowrap">{governance?.region ?? t("admin.models.undeclared")}</td>
                    <td className="num nowrap">
                      {typeof retention === "number"
                        ? t("admin.models.retention.days", {
                            count: formatInteger(locale, retention),
                          })
                        : t("admin.models.undeclared")}
                    </td>
                    <td className="nowrap">
                      {/* `null` and `undefined` are not "no": an undeclared training policy is
                          exactly the thing an operator has to go and ask about. */}
                      {typeof trains === "boolean"
                        ? trains
                          ? t("admin.models.training.yes")
                          : t("admin.models.training.no")
                        : t("admin.models.undeclared")}
                    </td>
                    <td>
                      {entry.task_classes.length > 0
                        ? entry.task_classes.join(", ")
                        : t("admin.models.undeclared")}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
