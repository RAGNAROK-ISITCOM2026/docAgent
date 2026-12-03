"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { SensitivityTag } from "@/components/ui";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { formatBytes } from "@/lib/format";
import { SENSITIVITY_VALUES, type Sensitivity } from "@/lib/contracts";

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
    form.reset();
    setSensitivity("sensitive");
    router.refresh();
  }

  return (
    <section className="panel stack" aria-labelledby="upload-title">
      <div className="section-head">
        <h2 id="upload-title">{t("workspace.upload.title")}</h2>
      </div>

      <form className="stack" onSubmit={submit}>
        <div className="field">
          <label className="dga-field-label" htmlFor="upload-file">
            {t("workspace.upload.file")}
          </label>
          <input id="upload-file" className="dga-control" name="file" type="file" required />
          <p className="dga-help">
            {t("workspace.upload.maxSize", { size: formatBytes(locale, maxBytes) })}
          </p>
        </div>

        {/* No corpus field. The corpus is an authorization scope, not something a depositor
            should have to name: surfacing it put an internal identifier in front of the user and
            let a typo file a document outside the scope its ACL was written for. The BFF supplies
            it server-side — see app/api/documents/route.ts. */}

        {/* The design system ships a sensitivity *tag*, not a selector; the control is a plain
            radio group, with the tag previewing the consequence of the choice. Each option is a
            card so the hit area is the whole row, not just the 16px dot. */}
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
              </span>
            ))}
          </div>
          <div className="row">
            <SensitivityTag sensitivity={sensitivity} />
            <p className="dga-help">{t("workspace.upload.sensitivity.required")}</p>
          </div>
        </fieldset>

        <p className="notice">{t("workspace.upload.quarantineNotice")}</p>

        <div className="form-actions">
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
