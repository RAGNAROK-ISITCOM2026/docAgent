import type { CSSProperties } from "react";
import Link from "next/link";
import { SensitivityTag } from "@/components/ui";
import { EmptyPanel } from "@/components/Panels";
import type { DocumentPage } from "@/lib/contracts";
import { formatDateTime, formatInteger, shortHash } from "@/lib/format";
import type { Locale } from "@/lib/i18n/config";
import type { Translate } from "@/lib/i18n/client";

/**
 * The library. A document is identified by its content hash and its id — never by its
 * filename, which is personal data this surface deliberately does not hold.
 */
export function DocumentList({
  page,
  locale,
  t,
}: {
  page: DocumentPage;
  locale: Locale;
  t: Translate;
}) {
  if (page.items.length === 0) {
    return (
      <EmptyPanel
        title={t("workspace.list.empty.title")}
        body={t("workspace.list.empty.body")}
      />
    );
  }

  return (
    /* Six columns do not fit a phone. The scroll container keeps every column
       readable instead of collapsing the table or truncating a hash. */
    <div>
      <p className="muted">{t("workspace.list.rag.explanation")}</p>
      <div className="table-scroll">
        <table>
          <caption>{t("workspace.list.title")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("workspace.list.column.reference")}</th>
              <th scope="col">{t("workspace.list.column.state")}</th>
              <th scope="col">{t("workspace.list.column.sensitivity")}</th>
              <th scope="col" className="num">
                {t("workspace.list.column.pages")}
              </th>
              <th scope="col">{t("workspace.list.column.rag")}</th>
              <th scope="col">{t("workspace.list.column.created")}</th>
            </tr>
          </thead>
          <tbody>
            {page.items.map((document, index) => (
              /* Rows arrive after the table; the stagger is capped so a long library is not
                 held back waiting for its last row. */
              <tr
                key={document.document_id}
                className="motion-rise"
                style={{ "--i": Math.min(index, 6), "--d": "200ms" } as CSSProperties}
              >
                <th scope="row">
                  <span className="row">
                    <Link className="ref-link" href={`/workspace/${document.document_id}`}>
                      <code>{shortHash(document.content_hash)}</code>
                    </Link>
                    {document.needs_review ? (
                      <span className="dga-chip chip-attention">
                        {t("workspace.list.needsReview")}
                      </span>
                    ) : null}
                  </span>
                </th>
                {/* Every enum renders through the catalog: the raw value is never user-facing. */}
                <td>
                  {/* The dot is a glance; the word is the state. */}
                  <span className="state-text" data-state={document.state}>
                    {t(`document.state.${document.state}`)}
                  </span>
                </td>
                <td>
                  <SensitivityTag sensitivity={document.sensitivity} />
                </td>
                <td className="num">{formatInteger(locale, document.page_count ?? null)}</td>
                <td className={document.rag_enabled ? "muted" : "subtle"}>
                  {document.rag_enabled
                    ? t("workspace.list.rag.enabled")
                    : t("workspace.list.rag.disabled")}
                </td>
                <td className="muted nowrap">{formatDateTime(locale, document.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
