"use client";

import { useState, type CSSProperties } from "react";
import { useRouter } from "next/navigation";
import { EmptyPanel } from "@/components/Panels";
import { PROVIDER_MODE_VALUES, type ProviderMode } from "@/lib/contracts";
import { formatInteger } from "@/lib/format";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";

export type ProviderSummary = {
  readonly providerId: string;
  readonly modelCount: number;
  /** Governance as the registry declares it, used only to seed the form's initial values. */
  readonly region: string | null;
  readonly retentionDays: number | null;
};

type Phase =
  | { kind: "idle" }
  | { kind: "sending" }
  | { kind: "done"; messageKey: string }
  | { kind: "error"; messageKey: string };

const stagger = (i: number) => ({ "--i": i }) as CSSProperties;

async function messageKeyFromFailure(response: Response): Promise<string> {
  const body: unknown = await response.json().catch(() => null);
  if (typeof body === "object" && body !== null && "message_key" in body) {
    return String((body as { message_key: unknown }).message_key);
  }
  return "error.unexpected";
}

/**
 * Provider activation, with the consent step the spec requires.
 *
 * Three things this surface deliberately does not do:
 *
 *  - **It collects no API key.** `Activation` declares no field for one and the API model is
 *    `extra="forbid"`, so a credential has nowhere to travel. A key is installed in the server's
 *    own custody, out of band. An input here would put one into a browser's form state.
 *  - **It offers no "automatic" mode and no fallback.** The three modes are the contract's three;
 *    a silent move from a local model to an external provider is what the privacy rules forbid.
 *  - **It does not claim to know what is active.** No endpoint reads an activation back, so the
 *    state is reported as unreadable rather than guessed from the registry.
 *
 * The acknowledgement is not decoration: the API refuses an activation with no recorded hash of
 * what was displayed, because without it there is no documented instruction. Submit stays
 * disabled until the operator ticks it, and the BFF refuses a body that arrives without it.
 */
export function ProviderPanel({
  providers,
  locale,
}: {
  providers: readonly ProviderSummary[];
  locale: Locale;
}) {
  const t = translator(locale);
  const router = useRouter();
  const [openProvider, setOpenProvider] = useState<string | null>(null);
  const [mode, setMode] = useState<ProviderMode>("A_local");
  const [endpointUrl, setEndpointUrl] = useState("");
  const [region, setRegion] = useState("");
  const [retentionDays, setRetentionDays] = useState("");
  const [dpaOnFile, setDpaOnFile] = useState(false);
  const [sensitiveAuthorised, setSensitiveAuthorised] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [deactivating, setDeactivating] = useState<string | null>(null);

  function open(provider: ProviderSummary) {
    setOpenProvider(provider.providerId);
    setMode("A_local");
    setEndpointUrl("");
    setRegion(provider.region ?? "");
    setRetentionDays(
      typeof provider.retentionDays === "number" ? String(provider.retentionDays) : "",
    );
    setDpaOnFile(false);
    setSensitiveAuthorised(false);
    // Reset on every open: an acknowledgement is about the text shown for *this* activation and
    // must never carry over from a previous one.
    setAcknowledged(false);
    setPhase({ kind: "idle" });
  }

  const needsEndpoint = mode !== "A_local";
  const retentionValue = retentionDays.length > 0 ? Number(retentionDays) : null;
  const retentionValid =
    retentionValue === null ||
    (Number.isInteger(retentionValue) && retentionValue >= 0 && retentionValue <= 36_500);
  const submittable =
    acknowledged && retentionValid && (!needsEndpoint || endpointUrl.trim().length > 0);

  async function activate(event: React.FormEvent<HTMLFormElement>, providerId: string) {
    event.preventDefault();
    if (!submittable) return;
    setPhase({ kind: "sending" });

    const response = await fetch(`/api/admin/providers/${encodeURIComponent(providerId)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode,
        ...(endpointUrl.trim().length > 0 ? { endpoint_url: endpointUrl.trim() } : {}),
        ...(region.trim().length > 0 ? { region: region.trim() } : {}),
        ...(retentionValue !== null ? { retention_days: retentionValue } : {}),
        dpa_on_file: dpaOnFile,
        external_sensitive_authorised: sensitiveAuthorised,
        // Consumed by the BFF and never forwarded: the API records its own hash of what was
        // shown, and a browser-asserted audit trail would be the record attesting to itself.
        acknowledged,
      }),
    });

    if (!response.ok) {
      setPhase({ kind: "error", messageKey: await messageKeyFromFailure(response) });
      return;
    }
    setPhase({ kind: "done", messageKey: "admin.providers.activated" });
    setOpenProvider(null);
    router.refresh();
  }

  async function deactivate(providerId: string) {
    setDeactivating(providerId);
    const response = await fetch(`/api/admin/providers/${encodeURIComponent(providerId)}`, {
      method: "DELETE",
    });
    setDeactivating(null);
    if (!response.ok) {
      setPhase({ kind: "error", messageKey: await messageKeyFromFailure(response) });
      return;
    }
    setPhase({ kind: "done", messageKey: "admin.providers.deactivated" });
    router.refresh();
  }

  return (
    <section
      className="panel stack motion-rise"
      style={stagger(3)}
      aria-labelledby="admin-providers-title"
    >
      <div className="section-head">
        <h2 id="admin-providers-title">{t("admin.providers.title")}</h2>
        <span className="num">{String(providers.length)}</span>
      </div>
      <p className="page-lead">{t("admin.providers.lead")}</p>
      <p className="subtle">{t("admin.providers.source")}</p>
      <p className="note">{t("admin.providers.nokey")}</p>

      {providers.length === 0 ? (
        <EmptyPanel
          title={t("admin.providers.empty.title")}
          body={t("admin.providers.empty.body")}
        />
      ) : (
        <ul className="stack">
          {providers.map((provider) => (
            <li key={provider.providerId} className="panel panel--sunken stack-tight">
              <div className="meta-row">
                <div className="meta-item">
                  <span className="meta-label">{t("admin.providers.title")}</span>
                  <span className="meta-value">
                    <code>{provider.providerId}</code>
                  </span>
                </div>
                <div className="meta-item">
                  <span className="meta-label">{t("admin.models.title")}</span>
                  <span className="meta-value">
                    {t("admin.providers.models", {
                      count: formatInteger(locale, provider.modelCount),
                    })}
                  </span>
                </div>
                <div className="meta-item">
                  <span className="meta-label">{t("admin.corpora.column.state")}</span>
                  <span className="meta-value muted">{t("admin.providers.state.unknown")}</span>
                </div>
              </div>

              <div className="form-actions">
                <button
                  type="button"
                  className="dga-button press"
                  onClick={() =>
                    openProvider === provider.providerId ? setOpenProvider(null) : open(provider)
                  }
                  aria-expanded={openProvider === provider.providerId}
                  aria-controls={`activation-${provider.providerId}`}
                >
                  {openProvider === provider.providerId
                    ? t("admin.providers.cancel")
                    : t("admin.providers.configure")}
                </button>
                <button
                  type="button"
                  className="dga-button press"
                  onClick={() => deactivate(provider.providerId)}
                  disabled={deactivating !== null}
                >
                  {deactivating === provider.providerId
                    ? t("admin.providers.deactivating")
                    : t("admin.providers.deactivate")}
                </button>
              </div>

              {openProvider === provider.providerId ? (
                <form
                  id={`activation-${provider.providerId}`}
                  className="stack"
                  onSubmit={(event) => activate(event, provider.providerId)}
                >
                  <fieldset>
                    <legend>{t("admin.providers.mode")}</legend>
                    <div className="choice-list">
                      {PROVIDER_MODE_VALUES.map((value) => (
                        <div key={value} className="choice">
                          <input
                            type="radio"
                            id={`mode-${provider.providerId}-${value}`}
                            name={`mode-${provider.providerId}`}
                            value={value}
                            checked={mode === value}
                            onChange={() => setMode(value)}
                          />
                          <label htmlFor={`mode-${provider.providerId}-${value}`}>
                            {t(`admin.providers.mode.${value}`)}
                          </label>
                        </div>
                      ))}
                    </div>
                    <p className="dga-help">{t("admin.providers.mode.help")}</p>
                  </fieldset>

                  {needsEndpoint ? (
                    <div className="field">
                      <label
                        className="dga-field-label"
                        htmlFor={`endpoint-${provider.providerId}`}
                      >
                        {t("admin.providers.endpoint")}
                      </label>
                      <input
                        id={`endpoint-${provider.providerId}`}
                        className="dga-control"
                        type="url"
                        inputMode="url"
                        maxLength={2048}
                        pattern="https://.*"
                        aria-describedby={`endpoint-help-${provider.providerId}`}
                        value={endpointUrl}
                        onChange={(event) => setEndpointUrl(event.currentTarget.value)}
                        required
                      />
                      <p id={`endpoint-help-${provider.providerId}`} className="dga-help">
                        {t("admin.providers.endpoint.help")}
                      </p>
                    </div>
                  ) : null}

                  <div className="field">
                    <label className="dga-field-label" htmlFor={`region-${provider.providerId}`}>
                      {t("admin.providers.region")}
                    </label>
                    <input
                      id={`region-${provider.providerId}`}
                      className="dga-control"
                      type="text"
                      maxLength={64}
                      pattern="[A-Za-z0-9_.\-]+"
                      aria-describedby={`region-help-${provider.providerId}`}
                      value={region}
                      onChange={(event) => setRegion(event.currentTarget.value)}
                    />
                    <p id={`region-help-${provider.providerId}`} className="dga-help">
                      {t("admin.providers.region.help")}
                    </p>
                  </div>

                  <div className="field">
                    <label className="dga-field-label" htmlFor={`retention-${provider.providerId}`}>
                      {t("admin.providers.retention")}
                    </label>
                    <input
                      id={`retention-${provider.providerId}`}
                      className="dga-control"
                      type="number"
                      min={0}
                      max={36500}
                      step={1}
                      aria-describedby={`retention-help-${provider.providerId}`}
                      value={retentionDays}
                      onChange={(event) => setRetentionDays(event.currentTarget.value)}
                    />
                    <p id={`retention-help-${provider.providerId}`} className="dga-help">
                      {t("admin.providers.retention.help")}
                    </p>
                  </div>

                  <div className="field">
                    <label className="choice">
                      <input
                        type="checkbox"
                        checked={dpaOnFile}
                        onChange={(event) => setDpaOnFile(event.currentTarget.checked)}
                      />
                      <span>{t("admin.providers.dpa")}</span>
                    </label>
                    <p className="dga-help">{t("admin.providers.dpa.help")}</p>
                  </div>

                  <div className="field">
                    <label className="choice">
                      <input
                        type="checkbox"
                        checked={sensitiveAuthorised}
                        onChange={(event) => setSensitiveAuthorised(event.currentTarget.checked)}
                      />
                      <span>{t("admin.providers.sensitive")}</span>
                    </label>
                    <p className="dga-help">{t("admin.providers.sensitive.help")}</p>
                  </div>

                  {/* The consent step. It names what leaves, where it goes, for how long, and
                      that the instruction is attributed to the person ticking the box. */}
                  <div className="note note--warn stack-tight">
                    <h4>{t("admin.providers.warning.title")}</h4>
                    <p>{t("admin.providers.warning.body")}</p>
                    <label className="choice">
                      <input
                        type="checkbox"
                        checked={acknowledged}
                        onChange={(event) => setAcknowledged(event.currentTarget.checked)}
                        aria-describedby={`ack-help-${provider.providerId}`}
                      />
                      <span>{t("admin.providers.acknowledge")}</span>
                    </label>
                    <p id={`ack-help-${provider.providerId}`} className="dga-help">
                      {t("admin.providers.acknowledge.required")}
                    </p>
                  </div>

                  <div className="form-actions">
                    <button
                      className="dga-button dga-button--primary press"
                      type="submit"
                      disabled={phase.kind === "sending" || !submittable}
                    >
                      {phase.kind === "sending"
                        ? t("admin.providers.submitting")
                        : t("admin.providers.submit")}
                    </button>
                  </div>
                </form>
              ) : null}
            </li>
          ))}
        </ul>
      )}

      <div className="form-feedback">
        <p role="status" aria-live="polite" className={phase.kind === "done" ? "notice" : ""}>
          {phase.kind === "done" ? t(phase.messageKey) : null}
        </p>
        <p role="alert" className={phase.kind === "error" ? "dga-error-text" : ""}>
          {phase.kind === "error" ? t(phase.messageKey) : null}
        </p>
      </div>
    </section>
  );
}
