import type { CSSProperties } from "react";
import Link from "next/link";
import { redirect } from "next/navigation";
import { DocumentStage } from "@/components/landing/DocumentStage";
import { serverSession } from "@/lib/bff/server";
import { i18n } from "@/lib/i18n";

/**
 * Landing page. A pre-login surface: no session read, no API call, no third-party resource, no
 * tracker. Everything it says is a property the repository can point at — it never claims the
 * platform is deployed, measured or GDPR-compliant.
 *
 * The hero shows the mechanism rather than asserting a value proposition: a page, the block a
 * claim came from, and the citation that binds them.
 */

type Stagger = CSSProperties & { "--i"?: number; "--d"?: string };

/** The parts of a citation, in resolution order. Values are machine notation, so they are the
 *  same in every locale; only the labels are translated. */
const CHAIN = [
  { key: "document", value: "supplier-agreement" },
  { key: "version", value: "v3" },
  { key: "hash", value: "9e1c…a04f" },
  { key: "page", value: "p.4" },
  { key: "block", value: "b-12" },
] as const;

/** Splits a display title at its first clause break (Latin or Arabic comma) so the second
 *  clause can be set apart. A title with no break is returned whole. */
function splitTitle(title: string): [string, string | null] {
  const match = /^(.+?[,،])\s+(.+)$/u.exec(title);
  return match === null ? [title, null] : [match[1]!, match[2]!];
}

function ArrowGlyph() {
  return (
    <svg className="landing-arrow" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
      <path d="M5 12h14M13 6l6 6-6 6" />
    </svg>
  );
}

export default async function LandingPage() {
  // The only session read in `(public)`, and only here: someone who is already signed in wants
  // the workspace, not the pitch. It reads the forwarded header, makes no API call, and the
  // privacy notice and AI disclosure stay reachable without any identity at all.
  if ((await serverSession()) !== null) redirect("/workspace");

  const { t } = await i18n();

  const pipeline = ["upload", "ocr", "ir", "agents", "evidence", "review", "export"] as const;
  const principles = ["provenance", "isolation", "privacy", "failClosed"] as const;
  const [titleLead, titleTail] = splitTitle(t("home.hero.title"));

  return (
    <div className="landing">
      <section className="hero" aria-labelledby="landing-title">
        <h1 id="landing-title" className="hero-title motion-rise" style={{ "--i": 0 } as Stagger}>
          {titleLead}
          {titleTail === null ? null : (
            <>
              {" "}
              <em className="hero-title-tail">{titleTail}</em>
            </>
          )}
        </h1>

        <div className="hero-claim">
          <p className="hero-lede motion-rise" style={{ "--i": 1 } as Stagger}>
            {t("home.hero.lead")}
          </p>
          <div className="hero-actions motion-rise" style={{ "--i": 2 } as Stagger}>
            <Link className="dga-button dga-button--primary dga-button--lg" href="/workspace">
              {t("home.hero.cta")}
              <ArrowGlyph />
            </Link>
            <Link className="dga-button dga-button--lg" href="/privacy-notice">
              {t("home.hero.secondary")}
            </Link>
          </div>
          {/* Said before anyone signs in, not buried in a settings page. */}
          <p className="hero-note motion-rise" style={{ "--i": 3 } as Stagger}>
            <svg className="hero-note-glyph" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false">
              <circle cx="12" cy="12" r="9" />
              <path d="M12 11v5M12 8h.01" />
            </svg>
            <span>{t("home.hero.aiNote")}</span>
          </p>
        </div>

        {/* Notation, not prose: the same reference form a real citation chip uses. */}
        <DocumentStage reference="p.4 / b-12" related="p.4 / b-13" />
      </section>

      <section className="landing-section" aria-labelledby="landing-citation">
        <p className="landing-folio" aria-hidden="true">§1</p>
        <div className="landing-body motion-reveal">
          <h2 id="landing-citation" className="landing-heading">{t("home.citation.title")}</h2>
          <p className="landing-lead">{t("home.citation.lead")}</p>
          <ol className="chain" aria-label={t("home.citation.chain")}>
            {CHAIN.map((link, index) => (
              <li key={link.key}>
                {index === 0 ? null : (
                  <svg
                    className="chain-arrow motion-grow-x"
                    viewBox="0 0 36 10"
                    fill="none"
                    aria-hidden="true"
                    focusable="false"
                    style={{ "--d": `${200 + index * 160}ms` } as Stagger}
                  >
                    <path d="M0 5h34M30 1.5 34 5l-4 3.5" />
                  </svg>
                )}
                <span className="chain-link">
                  <span className="chain-label">{t(`home.citation.${link.key}`)}</span>
                  <code className="chain-value" dir="ltr">{link.value}</code>
                </span>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section className="landing-section" aria-labelledby="landing-pipeline">
        <p className="landing-folio" aria-hidden="true">§2</p>
        <div className="landing-body">
          <div className="landing-head motion-reveal">
            <h2 id="landing-pipeline" className="landing-heading">{t("home.pipeline.title")}</h2>
            <p className="landing-aside">{t("home.pipeline.lead")}</p>
          </div>
          {/* Numbered because it genuinely is an ordered sequence and none of the
              steps is optional — the figure is a position, so it sits in the
              margin as reference matter rather than in a badge. */}
          <div className="sequence-frame">
            <span className="sequence-rule motion-grow-y" aria-hidden="true" />
            <ol className="sequence">
              {pipeline.map((step, index) => (
                <li key={step} className="motion-reveal">
                  <span className="sequence-figure" aria-hidden="true">
                    {index + 1}
                  </span>
                  <span className="sequence-body">
                    <span className="sequence-name">{t(`home.pipeline.${step}.title`)}</span>
                    <span className="muted">{t(`home.pipeline.${step}.body`)}</span>
                  </span>
                  <span className="sequence-tag">{t(`home.pipeline.${step}.tag`)}</span>
                </li>
              ))}
            </ol>
          </div>
        </div>
      </section>

      <section className="landing-section" aria-labelledby="landing-principles">
        <p className="landing-folio" aria-hidden="true">§3</p>
        <div className="landing-body">
          <h2 id="landing-principles" className="landing-heading motion-reveal">
            {t("home.principles.title")}
          </h2>
          {/* Statements, not entry points: ruled rows rather than clickable cards. */}
          <dl className="ruled">
            {principles.map((item) => (
              <div key={item} className="motion-reveal">
                <dt>{t(`home.principles.${item}.title`)}</dt>
                <dd>
                  <p>{t(`home.principles.${item}.body`)}</p>
                  {/* A specimen of what the rule produces: a log line, a refusal. */}
                  <pre className="ruled-specimen">{t(`home.principles.${item}.specimen`)}</pre>
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </section>

      <section className="landing-section landing-section--status" aria-labelledby="landing-status">
        <p className="landing-folio" aria-hidden="true">§4</p>
        <div className="landing-body landing-status motion-reveal">
          <div className="landing-status-text">
            <h2 id="landing-status" className="landing-status-title">
              <span className="landing-status-dot" aria-hidden="true" />
              {t("home.status.title")}
            </h2>
            <p className="landing-status-body">{t("home.status.body")}</p>
          </div>
          <Link className="dga-button dga-button--primary dga-button--lg" href="/workspace">
            {t("home.hero.cta")}
            <ArrowGlyph />
          </Link>
        </div>
      </section>
    </div>
  );
}
