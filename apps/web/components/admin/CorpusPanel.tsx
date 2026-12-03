"use client";

import { useState, type CSSProperties } from "react";
import { useRouter } from "next/navigation";
import { EmptyPanel } from "@/components/Panels";
import { CORPUS_ID_PATTERN, DOCUMENT_TYPE_PATTERN, type CorpusMapping } from "@/lib/contracts";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

type Phase =
  | { kind: "idle" }
  | { kind: "sending" }
  | { kind: "done"; messageKey: string }
  | { kind: "error"; messageKey: string };

const stagger = (i: number) => ({ "--i": i }) as CSSProperties;

/** The one way a failure reaches this surface: a catalogue key, never upstream prose. */
async function messageKeyFromFailure(response: Response): Promise<string> {
  const body: unknown = await response.json().catch(() => null);
  if (typeof body === "object" && body !== null && "message_key" in body) {
    return String((body as { message_key: unknown }).message_key);
  }
  return "error.unexpected";
}

/**
 * The corpus-to-document-type mapping: the configuration that decides whether this tenant can
 * upload anything at all.
 *
 * The empty state is the important one. An unmapped corpus refuses every upload with
 * `corpus_blocked`, which is correct fail-closed behaviour rather than a defect — so the empty
 * panel states the consequence plainly instead of reading as "nothing here yet".
 */
export function CorpusPanel({
  mappings,
  defaultCorpus,
  locale,
}: {
  mappings: readonly CorpusMapping[];
  /** Resolved server-side; the browser never chooses the corpus an upload goes to. */
  defaultCorpus: string;
  locale: Locale;
}) {
  const t = translator(locale);
  const router = useRouter();
  const [corpusId, setCorpusId] = useState(defaultCorpus);
  const [documentType, setDocumentType] = useState("");
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [withdrawing, setWithdrawing] = useState<string | null>(null);

  const active = mappings.filter((mapping) => mapping.active);
  const defaultIsMapped = active.some((mapping) => mapping.corpus_id === defaultCorpus);

  // Mirrors the BFF's own checks so the operator is told which field is wrong before a round
  // trip. The BFF refuses the same values regardless; this is a courtesy, not the control.
  const corpusValid = CORPUS_ID_PATTERN.test(corpusId);
  const typeValid = DOCUMENT_TYPE_PATTERN.test(documentType);

  async function configure(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!corpusValid || !typeValid) return;
    setPhase({ kind: "sending" });

    // No idempotency key: `PUT` names the resource, so the API requires none and a repeat with
    // the same document type changes nothing.
    const response = await fetch(`/api/admin/corpora/${encodeURIComponent(corpusId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ document_type: documentType }),
    });

    if (!response.ok) {
      setPhase({ kind: "error", messageKey: await messageKeyFromFailure(response) });
      return;
    }
    setPhase({ kind: "done", messageKey: "admin.corpora.configure.done" });
    setDocumentType("");
    router.refresh();
  }

  async function withdraw(id: string) {
    setWithdrawing(id);
    const response = await fetch(`/api/admin/corpora/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    setWithdrawing(null);
    if (!response.ok) {
      setPhase({ kind: "error", messageKey: await messageKeyFromFailure(response) });
      return;
    }
    setPhase({ kind: "done", messageKey: "admin.corpora.withdrawn" });
    router.refresh();
  }

  return (
    <section
      className="panel stack motion-rise"
      style={stagger(1)}
      aria-labelledby="admin-corpora-title"
    >
      <div className="section-head">
        <h2 id="admin-corpora-title">{t("admin.corpora.title")}</h2>
        <span className="num">{String(active.length)}</span>
      </div>
      <p className="page-lead">{t("admin.corpora.lead")}</p>

      {/* Which corpus an upload actually uses is a server decision, so naming it here is the
          only way an operator can tell which row has to exist. */}
      <div className="meta-row">
        <div className="meta-item">
          <span className="meta-label">{t("admin.corpora.default.label")}</span>
          <span className="meta-value">
            <code>{defaultCorpus}</code>
          </span>
        </div>
      </div>
      <p className="subtle">{t("admin.corpora.default.help")}</p>

      {mappings.length === 0 ? (
        <EmptyPanel title={t("admin.corpora.empty.title")} body={t("admin.corpora.empty.body")} />
      ) : (
        <div className="table-scroll">
          <table>
            <caption className="muted">{t("admin.corpora.title")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("admin.corpora.column.corpus")}</th>
                <th scope="col">{t("admin.corpora.column.type")}</th>
                <th scope="col">{t("admin.corpora.column.state")}</th>
                <th scope="col">{t("admin.corpora.column.action")}</th>
              </tr>
            </thead>
            <tbody>
              {mappings.map((mapping) => (
                <tr key={mapping.corpus_id}>
                  <td>
                    <code>{mapping.corpus_id}</code>
                  </td>
                  <td>
                    <code>{mapping.document_type}</code>
                  </td>
                  <td>
                    {/* State is carried by the word, not by the colour. */}
                    <span className="state-text" data-state={mapping.active ? "ready" : "erased"}>
                      {mapping.active
                        ? t("admin.corpora.state.active")
                        : t("admin.corpora.state.withdrawn")}
                    </span>
                  </td>
                  <td>
                    {mapping.active ? (
                      <button
                        type="button"
                        className="dga-button press"
                        onClick={() => withdraw(mapping.corpus_id)}
                        disabled={withdrawing !== null}
                      >
                        {withdrawing === mapping.corpus_id
                          ? t("admin.corpora.withdrawing")
                          : t("admin.corpora.withdraw")}
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Says the consequence out loud whenever the corpus uploads actually use is unmapped —
          including the case where some other corpus is mapped, which otherwise looks configured. */}
      {!defaultIsMapped && mappings.length > 0 ? (
        <p className="blocked" role="status">
          {t("admin.corpora.empty.body")}
        </p>
      ) : null}

      <form className="stack" onSubmit={configure} aria-labelledby="admin-corpora-form-title">
        <h3 id="admin-corpora-form-title">{t("admin.corpora.configure.title")}</h3>

        <div className="field">
          <label className="dga-field-label" htmlFor="admin-corpus-id">
            {t("admin.corpora.configure.corpus")}
          </label>
          <input
            id="admin-corpus-id"
            className="dga-control"
            type="text"
            maxLength={64}
            pattern="[A-Za-z0-9_\-]+"
            aria-describedby="admin-corpus-id-help"
            value={corpusId}
            onChange={(event) => setCorpusId(event.currentTarget.value)}
            required
          />
          <p id="admin-corpus-id-help" className="dga-help">
            {t("admin.corpora.configure.corpus.help")}
          </p>
        </div>

        <div className="field">
          <label className="dga-field-label" htmlFor="admin-document-type">
            {t("admin.corpora.configure.type")}
          </label>
          <input
            id="admin-document-type"
            className="dga-control"
            type="text"
            maxLength={64}
            pattern="[a-z0-9_]+"
            aria-describedby="admin-document-type-help"
            value={documentType}
            onChange={(event) => setDocumentType(event.currentTarget.value)}
            required
          />
          <p id="admin-document-type-help" className="dga-help">
            {t("admin.corpora.configure.type.help")}
          </p>
        </div>

        <p className="note note--warn">{t("admin.corpora.note")}</p>

        <div className="form-actions">
          <button
            className="dga-button dga-button--primary press"
            type="submit"
            disabled={phase.kind === "sending" || !corpusValid || !typeValid}
          >
            {phase.kind === "sending"
              ? t("admin.corpora.configure.submitting")
              : t("admin.corpora.configure.submit")}
          </button>
        </div>

        <div className="form-feedback">
          <p role="status" aria-live="polite" className={phase.kind === "done" ? "notice" : ""}>
            {phase.kind === "done" ? t(phase.messageKey) : null}
          </p>
          <p role="alert" className={phase.kind === "error" ? "dga-error-text" : ""}>
            {phase.kind === "error" ? t(phase.messageKey) : null}
          </p>
        </div>
      </form>
    </section>
  );
}
