import { EmptyPanel } from "@/components/Panels";
import type { RightsRequestState } from "@/lib/contracts";
import { formatDateTime, formatInteger } from "@/lib/format";
import type { Translate } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

/**
 * Per-store erasure checklist. A store that reports `unverifiable` keeps the request open and
 * access blocked; the surface states that in words rather than rounding the request up to
 * complete. `proof_count` is residual matches after erasure — anything but 0 is a failure.
 */
export function RightsRequestList({
  requests,
  locale,
  t,
}: {
  requests: readonly RightsRequestState[];
  locale: Locale;
  t: Translate;
}) {
  if (requests.length === 0) {
    return (
      <EmptyPanel title={t("privacy.list.empty.title")} body={t("privacy.list.empty.body")} />
    );
  }

  return (
    <div className="stack">
      {requests.map((request) => (
        <section key={request.request_id} className="panel stack-tight">
          <h3>
            <code>{request.request_id}</code>
          </h3>
          <p className="row">
            <span>{t(`privacy.request.kind.${request.kind}`)}</span>
            <span>{t(`privacy.state.${request.state}`)}</span>
            <span className="muted">
              {t("privacy.list.column.opened")} {formatDateTime(locale, request.opened_at)}
            </span>
          </p>

          {request.access_blocked ? (
            <p className="blocked" role="status">
              {t("privacy.accessBlocked")}
            </p>
          ) : null}

          <table>
            <caption>{t("privacy.stores.title")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("privacy.stores.column.store")}</th>
                <th scope="col">{t("privacy.stores.column.action")}</th>
                <th scope="col">{t("privacy.stores.column.state")}</th>
                <th scope="col">{t("privacy.stores.column.verified")}</th>
                <th scope="col">{t("privacy.stores.column.proof")}</th>
              </tr>
            </thead>
            <tbody>
              {request.stores.map((store) => (
                <tr key={`${request.request_id}:${store.store}`}>
                  <th scope="row">
                    <code>{store.store}</code>
                  </th>
                  <td>{t(`privacy.store.action.${store.action}`)}</td>
                  <td>{t(`privacy.store.state.${store.state}`)}</td>
                  <td>{formatDateTime(locale, store.verified_at)}</td>
                  <td>
                    {store.proof_count === 0
                      ? t("privacy.store.proof.clean")
                      : store.proof_count === null || store.proof_count === undefined
                        ? ""
                        : t("privacy.store.proof.residual", {
                            count: formatInteger(locale, store.proof_count),
                          })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </div>
  );
}
