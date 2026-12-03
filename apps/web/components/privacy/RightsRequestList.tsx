import type { CSSProperties } from "react";
import { EmptyPanel } from "@/components/Panels";
import type { RightsRequestState } from "@/lib/contracts";
import { formatDateTime, formatInteger } from "@/lib/format";
import type { Translate } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

type StoreState = RightsRequestState["stores"][number]["state"];

const stagger = (i: number, delay?: string) =>
  ({ "--i": i, ...(delay ? { "--d": delay } : {}) }) as CSSProperties;

/** A glyph beside every state word, so the ledger reads in greyscale and in print. */
function StoreGlyph({ state }: { state: StoreState }) {
  const stroke = { fill: "none", stroke: "currentColor", strokeWidth: 1.5 } as const;
  if (state === "done") {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" className="privacy-glyph">
        <path d="M5 12.5l4.5 4.5L19 7" {...stroke} strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  if (state === "failed") {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" className="privacy-glyph">
        <path d="M7 7l10 10M17 7L7 17" {...stroke} strokeLinecap="round" />
      </svg>
    );
  }
  if (state === "unverifiable") {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true" className="privacy-glyph">
        <path d="M9.5 9a2.5 2.5 0 1 1 3.6 2.2c-.7.4-1.1 1-1.1 1.8v.5" {...stroke} strokeLinecap="round" />
        <path d="M12 17.5v.01" {...stroke} strokeLinecap="round" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className="privacy-glyph">
      <circle cx="12" cy="12" r="6.5" {...stroke} />
    </svg>
  );
}

function LockGlyph() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className="privacy-glyph">
      <rect x="5" y="11" width="14" height="9" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
      <path d="M8 11V8a4 4 0 0 1 8 0v3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
    </svg>
  );
}

function proofText(proofCount: number | null | undefined, locale: Locale, t: Translate) {
  if (proofCount === 0) return t("privacy.store.proof.clean");
  if (proofCount === null || proofCount === undefined) return "";
  return t("privacy.store.proof.residual", { count: formatInteger(locale, proofCount) });
}

function RequestsTable({
  requests,
  locale,
  t,
}: {
  requests: readonly RightsRequestState[];
  locale: Locale;
  t: Translate;
}) {
  return (
    <div className="privacy-scroll">
      <table className="privacy-table privacy-requests">
        <caption>{t("privacy.list.title")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("privacy.request.kind")}</th>
            <th scope="col">{t("privacy.list.column.opened")}</th>
            <th scope="col">{t("privacy.stores.column.state")}</th>
          </tr>
        </thead>
        <tbody>
          {requests.map((request) => (
            <tr key={request.request_id} data-state={request.state}>
              <th scope="row">
                <a className="privacy-requests__link" href={`#request-${request.request_id}`}>
                  <span className="privacy-requests__kind">
                    {t(`privacy.request.kind.${request.kind}`)}
                  </span>
                  <code className="privacy-mono">{request.request_id}</code>
                </a>
              </th>
              <td className="privacy-mono">{formatDateTime(locale, request.opened_at)}</td>
              <td>
                <span className="privacy-requests__state">
                  {/* The one looping motion on the page: this request is still being worked. */}
                  {request.state === "in_progress" ? (
                    <span className="privacy-live motion-live" aria-hidden="true" />
                  ) : null}
                  {t(`privacy.state.${request.state}`)}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function StoreRow({
  store,
  index,
  locale,
  t,
}: {
  store: RightsRequestState["stores"][number];
  index: number;
  locale: Locale;
  t: Translate;
}) {
  return (
    <tr className="motion-rise" style={stagger(index, "300ms")} data-state={store.state}>
      <th scope="row">
        <span className="privacy-ledger__line" aria-hidden="true">
          {String(index + 1).padStart(2, "0")}
        </span>
        <code>{store.store}</code>
      </th>
      <td>{t(`privacy.store.action.${store.action}`)}</td>
      <td>
        <span className="privacy-state" data-state={store.state}>
          <StoreGlyph state={store.state} />
          {t(`privacy.store.state.${store.state}`)}
        </span>
      </td>
      <td className="privacy-num-col privacy-mono" data-residual={store.proof_count ? "true" : undefined}>
        {proofText(store.proof_count, locale, t)}
      </td>
      <td className="privacy-num-col privacy-mono">{formatDateTime(locale, store.verified_at)}</td>
    </tr>
  );
}

function StoreLedger({
  request,
  locale,
  t,
}: {
  request: RightsRequestState;
  locale: Locale;
  t: Translate;
}) {
  const titleId = `request-${request.request_id}-title`;
  return (
    <section
      id={`request-${request.request_id}`}
      className="privacy-ledger"
      aria-labelledby={titleId}
      tabIndex={-1}
    >
      <div className="privacy-ledger__head">
        <h3 id={titleId}>{t("privacy.stores.title")}</h3>
        <p className="privacy-mono">
          {`${request.request_id} · ${t(`privacy.request.kind.${request.kind}`)} · ${t(`privacy.state.${request.state}`)}`}
        </p>
      </div>

      {/* The table below states every store in words; the line is its summary at a glance. */}
      <div className="privacy-progress" aria-hidden="true">
        {request.stores.map((store, i) => (
          <span key={store.store} data-state={store.state}>
            <span className="motion-grow-x" style={stagger(0, `${500 + i * 120}ms`)} />
          </span>
        ))}
      </div>

      {request.access_blocked ? (
        <p className="blocked privacy-blocked motion-fade" role="status" style={stagger(0, "900ms")}>
          <LockGlyph />
          {t("privacy.accessBlocked")}
        </p>
      ) : null}

      <div className="privacy-scroll">
        <table className="privacy-table privacy-ledger__table">
          <caption>{t("privacy.stores.title")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("privacy.stores.column.store")}</th>
              <th scope="col">{t("privacy.stores.column.action")}</th>
              <th scope="col">{t("privacy.stores.column.state")}</th>
              <th scope="col" className="privacy-num-col">{t("privacy.stores.column.proof")}</th>
              <th scope="col" className="privacy-num-col">{t("privacy.stores.column.verified")}</th>
            </tr>
          </thead>
          <tbody>
            {request.stores.map((store, i) => (
              <StoreRow
                key={`${request.request_id}:${store.store}`}
                store={store}
                index={i}
                locale={locale}
                t={t}
              />
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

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
    <div className="privacy-list">
      <RequestsTable requests={requests} locale={locale} t={t} />
      {requests.map((request) => (
        <StoreLedger key={request.request_id} request={request} locale={locale} t={t} />
      ))}
    </div>
  );
}
