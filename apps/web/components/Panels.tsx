import type { Translate } from "@/lib/i18n/client";
import type { SafeError } from "@/lib/bff/errors";

/** `packages/ui` publishes no empty/error primitive, so these are plain semantic blocks styled
 *  by its tokens. They hold no business rule: a surface decides when to show one. */

/** Decorative glyph above a state's title; the title carries the meaning. */
function StateGlyph({ path }: { path: string }) {
  return (
    <svg
      className="state-card__glyph"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={path} />
    </svg>
  );
}

export function EmptyPanel({ title, body }: { title: string; body: string }) {
  return (
    <div className="state-card">
      <StateGlyph path="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M9 13h6M9 17h4" />
      <p className="state-card__title">{title}</p>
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
    <div className="state-card state-card--error" role="alert">
      <StateGlyph path="M12 3l9.5 17h-19zM12 10v4M12 17h.01" />
      <p className="state-card__title">{t("app.error.title")}</p>
      <p>{t(error.messageKey)}</p>
      <p className="subtle">
        {t("app.error.correlation")}: <code>{error.correlationId}</code>
      </p>
    </div>
  );
}
