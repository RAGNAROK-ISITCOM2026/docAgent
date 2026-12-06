"use client";

import { useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { SensitivityTag } from "@/components/ui";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { formatBytes } from "@/lib/format";
import { SENSITIVITY_VALUES, type Sensitivity } from "@/lib/contracts";

const DOCUMENT_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

type State =
  | { phase: "idle" }
  | { phase: "sending" }
  | { phase: "accepted" }
  | { phase: "refused"; messageKey: string };

/**
 * Posts to the BFF, which accepts the document into quarantine and returns. The browser never
 * uploads to object storage and never talks to a provider; `connect-src 'self'` enforces it.
 */
export function Uploader({ locale, maxBytes }: { locale: Locale; maxBytes: number }) {
  const t = translator(locale);
  const router = useRouter();
  // Unknown sensitivity is Sensitive. The control starts at the restrictive end, so an
  // unchanged default can never widen what may be done with the document.
  const [sensitivity, setSensitivity] = useState<Sensitivity>("sensitive");
  const [state, setState] = useState<State>({ phase: "idle" });
  /**
   * One idempotency key per PENDING submission, not per attempt.
   *
   * `lib/bff/headers.ts:writeIdempotencyKey` cannot derive a key for this route on its own: a
   * multipart body has no canonical form the BFF could hash without buffering the file, and the
   * BFF must not buffer it. Deriving from the route alone would give every upload by one user
   * the same key, so the second would replay the first. So the surface fixes the identity, which
   * is what that helper's contract asks for, and the API stops logging
   * `document.upload.not_idempotent reason_code=no_idempotency_key` on every deposit.
   *
   * A ref, not state: changing it must not re-render, and a double submit has to observe the
   * value the first click wrote. Held across a failed attempt so a retry of the SAME submission
   * deduplicates; cleared on success and whenever the chosen file changes, because the API
   * hashes the body beside the key and reusing one for different bytes is a `conflict`.
   */
  const pendingKey = useRef<string | null>(null);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const file = data.get("file");

    if (!(file instanceof File) || file.size === 0) {
      setState({ phase: "refused", messageKey: "workspace.upload.noFile" });
      return;
    }
    // Refuse locally first: a rejection the user can read beats a reset connection.
    if (file.size > maxBytes) {
      setState({ phase: "refused", messageKey: "workspace.upload.tooLarge" });
      return;
    }

    data.set("sensitivity", sensitivity);
    pendingKey.current ??= crypto.randomUUID();
    data.set("idempotency_key", pendingKey.current);
    setState({ phase: "sending" });

    const response = await fetch("/api/documents", { method: "POST", body: data });
    const body: unknown = await response.json().catch(() => null);

    if (!response.ok) {
      // Only a catalogue key reaches the screen: never the filename, never an upstream body.
      setState({
        phase: "refused",
        messageKey:
          typeof body === "object" && body !== null && "message_key" in body
            ? String((body as { message_key: unknown }).message_key)
            : "error.unexpected",
      });
      return;
    }

    setState({ phase: "accepted" });
    // The write landed, so the next deposit is a different one and must not replay this.
    pendingKey.current = null;
    form.reset();
    setSensitivity("sensitive");
    // Open the new document: scan and OCR progress is shown there (it refreshes itself while
    // they run). The id is shape-checked so a response cannot steer the navigation elsewhere.
    const documentId =
      typeof body === "object" && body !== null && "document_id" in body
        ? (body as { document_id: unknown }).document_id
        : null;
    if (typeof documentId === "string" && DOCUMENT_ID.test(documentId)) {
      router.push(`/workspace/${encodeURIComponent(documentId)}`);
      return;
    }
    router.refresh();
  }

  return (
    <section className="panel stack" aria-labelledby="upload-title">
      <div className="section-head">
        <h2 id="upload-title">{t("workspace.upload.title")}</h2>
      </div>

      <form className="stack" onSubmit={submit}>
        {/* The dashed zone frames the native file input rather than replacing it, so the
            browser's own picker, drop target and chosen-file readout keep working. */}
        <div className="field dropzone">
          <label className="dropzone-label" htmlFor="upload-file">
            <svg
              className="dropzone-icon"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
              focusable="false"
            >
              <path d="M12 16V4M7 9l5-5 5 5M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" />
            </svg>
            {t("workspace.upload.file")}
          </label>
          <input
            id="upload-file"
            className="dga-control"
            name="file"
            type="file"
            required
            // A different file is a different write. Dropping the key here means the next
            // submit mints a fresh one, instead of reusing a key the API has already bound to
            // the previous body - which it answers with `conflict`, not the new upload.
            onChange={() => {
              pendingKey.current = null;
            }}
          />
          <p className="dga-help dropzone-help">
            {t("workspace.upload.maxSize", { size: formatBytes(locale, maxBytes) })}
          </p>
        </div>

        {/* No corpus field. The corpus is an authorization scope, not something a depositor
            should have to name: surfacing it put an internal identifier in front of the user and
            let a typo file a document outside the scope its ACL was written for. The BFF supplies
            it server-side — see app/api/documents/route.ts. */}

        {/* The design system ships a sensitivity *tag*, not a selector; the control is a plain
            radio group, with the tag previewing the consequence of the choice. Each option is a
            ruled row whose label fills it, so the hit area is the whole row, not just the 16px
            dot. */}
        <fieldset className="stack-tight">
          <legend>{t("workspace.upload.sensitivity")}</legend>
          <div className="choice-list">
            {SENSITIVITY_VALUES.map((level) => (
              <span key={level} className="choice">
                <input
                  id={`sensitivity-${level}`}
                  type="radio"
                  name="sensitivity-choice"
                  value={level}
                  checked={sensitivity === level}
                  onChange={() => setSensitivity(level)}
                />
                <label htmlFor={`sensitivity-${level}`}>
                  {t(`workspace.upload.sensitivity.${level}`)}
                </label>
                {/* A shape per level, so the scale does not rest on colour. */}
                <span className="sensitivity-glyph" data-sensitivity={level} aria-hidden="true" />
              </span>
            ))}
          </div>
          <div className="row">
            <SensitivityTag sensitivity={sensitivity} />
            <p className="dga-help">{t("workspace.upload.sensitivity.required")}</p>
          </div>
        </fieldset>

        <p className="note note--warn">
          <svg
            className="note-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
            focusable="false"
          >
            <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6zM12 8v5M12 16h.01" />
          </svg>
          <span>{t("workspace.upload.quarantineNotice")}</span>
        </p>

        <div className="form-actions form-actions--block">
          <button
            className="dga-button dga-button--primary"
            type="submit"
            disabled={state.phase === "sending"}
          >
            {state.phase === "sending"
              ? t("workspace.upload.submitting")
              : t("workspace.upload.submit")}
          </button>
        </div>
      </form>

      {/* Both outcomes are announced, so the result does not depend on noticing a pixel move. */}
      <div className="form-feedback">
        <p role="status" aria-live="polite" className={state.phase === "accepted" ? "notice" : ""}>
          {state.phase === "accepted" ? t("workspace.upload.accepted") : null}
        </p>
        <p role="alert" className={state.phase === "refused" ? "dga-error-text" : ""}>
          {state.phase === "refused" ? t(state.messageKey) : null}
        </p>
      </div>
    </section>
  );
}
