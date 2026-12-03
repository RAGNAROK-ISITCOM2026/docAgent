"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { RIGHTS_KIND_VALUES as KINDS, RIGHTS_SCOPE_VALUES as SCOPES } from "@/lib/contracts";

type Phase =
  | { kind: "idle" }
  | { kind: "sending" }
  | { kind: "done" }
  | { kind: "error"; messageKey: string };

export function RightsRequestForm({ locale }: { locale: Locale }) {
  const t = translator(locale);
  const router = useRouter();
  const [kind, setKind] = useState<(typeof KINDS)[number]>("access");
  const [scope, setScope] = useState<(typeof SCOPES)[number]>("subject");
  const [documentId, setDocumentId] = useState("");
  const [subjectRef, setSubjectRef] = useState("");
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [writeKey, rotateWriteKey] = useWriteKey();

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPhase({ kind: "sending" });

    const response = await fetch("/api/privacy/rights-requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kind,
        scope,
        ...(scope === "document" && documentId.length > 0 ? { document_id: documentId } : {}),
        ...(scope === "subject" && subjectRef.length > 0 ? { subject_ref: subjectRef } : {}),
        // Carried in the header by the BFF, not in the body: `RightsRequest` declares no such
        // field. A double submit must not open a second request for the same right.
        idempotency_key: writeKey(),
      }),
    });

    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null);
      const key =
        typeof body === "object" && body !== null && "message_key" in body
          ? String((body as { message_key: unknown }).message_key)
          : "error.unexpected";
      setPhase({ kind: "error", messageKey: key });
      return;
    }

    setPhase({ kind: "done" });
    setDocumentId("");
    setSubjectRef("");
    rotateWriteKey();
    router.refresh();
  }

  return (
    <form className="privacy-form" onSubmit={submit} aria-labelledby="rights-title">
      <h2 id="rights-title" className="privacy-form__title">{t("privacy.request.title")}</h2>

      {/* Radios rather than a select: six rights read better as a list than behind a click. */}
      <fieldset className="privacy-rights">
        <legend>{t("privacy.request.kind")}</legend>
        {KINDS.map((value) => (
          <label key={value} className="privacy-rights__option">
            <input
              type="radio"
              name="rights-kind"
              value={value}
              checked={kind === value}
              onChange={() => setKind(value)}
            />
            <span>{t(`privacy.request.kind.${value}`)}</span>
          </label>
        ))}
      </fieldset>

      <fieldset className="privacy-scope">
        <legend>{t("privacy.request.scope")}</legend>
        <div className="privacy-scope__track">
          {SCOPES.map((value) => (
            <label key={value} className="privacy-scope__option press">
              <input
                type="radio"
                name="rights-scope"
                value={value}
                checked={scope === value}
                onChange={() => setScope(value)}
              />
              <span>{t(`privacy.request.scope.${value}`)}</span>
            </label>
          ))}
        </div>
      </fieldset>

      {scope === "document" ? (
        <div className="field">
          <label className="dga-field-label" htmlFor="rights-document">
            {t("privacy.request.documentId")}
          </label>
          <input
            id="rights-document"
            className="dga-control"
            type="text"
            maxLength={64}
            pattern="[A-Za-z0-9_.:\-]+"
            value={documentId}
            onChange={(event) => setDocumentId(event.currentTarget.value)}
            required
          />
        </div>
      ) : null}

      {scope === "subject" ? (
        <div className="field">
          <label className="dga-field-label" htmlFor="rights-subject">
            {t("privacy.request.subjectRef")}
          </label>
          <input
            id="rights-subject"
            className="dga-control"
            type="text"
            maxLength={64}
            pattern="[A-Za-z0-9_.:\-]+"
            aria-describedby="rights-subject-help"
            value={subjectRef}
            onChange={(event) => setSubjectRef(event.currentTarget.value)}
            required
          />
          {/* The BFF rejects anything outside the pseudonymous pattern, so an email typed here
              is refused rather than forwarded. */}
          <p id="rights-subject-help" className="dga-help">
            {t("privacy.request.subjectRef.help")}
          </p>
        </div>
      ) : null}

      <div className="form-actions">
        <button
          className="dga-button dga-button--primary privacy-form__submit"
          type="submit"
          disabled={phase.kind === "sending"}
        >
          {phase.kind === "sending"
            ? t("privacy.request.submitting")
            : t("privacy.request.submit")}
        </button>
      </div>

      <div className="form-feedback">
        <p role="status" aria-live="polite" className={phase.kind === "done" ? "notice" : ""}>
          {phase.kind === "done" ? t("privacy.request.opened") : null}
        </p>
        <p role="alert" className={phase.kind === "error" ? "dga-error-text" : ""}>
          {phase.kind === "error" ? t(phase.messageKey) : null}
        </p>
      </div>
    </form>
  );
}
