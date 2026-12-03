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
    <div className="table-scroll">
      <table>
        <caption>{t("workspace.list.title")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("workspace.list.column.reference")}</th>
            <th scope="col">{t("workspace.list.column.state")}</th>
            <th scope="col">{t("workspace.list.column.sensitivity")}</th>
            <th scope="col">{t("workspace.list.column.pages")}</th>
            <th scope="col">{t("workspace.list.column.rag")}</th>
            <th scope="col">{t("workspace.list.column.created")}</th>
          </tr>
        </thead>
        <tbody>
          {page.items.map((document) => (
            <tr key={document.document_id}>
              <th scope="row">
                <span className="row">
                  <Link href={`/workspace/${document.document_id}`}>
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
              <td>{t(`document.state.${document.state}`)}</td>
              <td>
                <SensitivityTag sensitivity={document.sensitivity} />
              </td>
              <td>{formatInteger(locale, document.page_count ?? null)}</td>
              <td>
                {document.rag_enabled
                  ? t("workspace.list.rag.enabled")
                  : t("workspace.list.rag.disabled")}
              </td>
              <td>{formatDateTime(locale, document.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
