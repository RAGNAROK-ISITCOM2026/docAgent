import type { Translate } from "@/lib/i18n/client";
import type { SafeError } from "@/lib/bff/errors";

/** `packages/ui` publishes no empty/error primitive, so these are plain semantic blocks styled
 *  by its tokens. They hold no business rule: a surface decides when to show one. */

export function EmptyPanel({ title, body }: { title: string; body: string }) {
  return (
    <div className="panel stack-tight">
      <p>
        <strong>{title}</strong>
      </p>
      <p className="muted">{body}</p>
    </div>
  );
}

/**
 * The only way a failure is shown. It renders a catalogue message and the correlation id —
 * never an upstream message, body or stack, which is why `SafeError` carries none.
 */
export function ErrorPanel({ error, t }: { error: SafeError; t: Translate }) {
  return (
    <div className="panel stack-tight" role="alert">
      <p>
        <strong>{t("app.error.title")}</strong>
      </p>
      <p>{t(error.messageKey)}</p>
      <p className="muted">
        {t("app.error.correlation")}: <code>{error.correlationId}</code>
      </p>
    </div>
  );
}
