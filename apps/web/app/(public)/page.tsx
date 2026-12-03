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
export default async function LandingPage() {
  // The only session read in `(public)`, and only here: someone who is already signed in wants
  // the workspace, not the pitch. It reads the forwarded header, makes no API call, and the
  // privacy notice and AI disclosure stay reachable without any identity at all.
  if ((await serverSession()) !== null) redirect("/workspace");

  const { t } = await i18n();

  const pipeline = ["upload", "ocr", "ir", "agents", "evidence", "review", "export"] as const;
  const principles = ["provenance", "privacy", "isolation", "failClosed"] as const;

  return (
    <div>
      <section className="hero">
        <div className="hero-claim">
          <h1 className="hero-title">{t("home.hero.title")}</h1>
          <p className="hero-lede">{t("home.hero.lead")}</p>
          <div className="hero-actions">
            <Link className="dga-button dga-button--primary dga-button--lg" href="/workspace">
              {t("home.hero.cta")}
            </Link>
            <Link className="dga-button dga-button--lg" href="/privacy-notice">
              {t("home.hero.secondary")}
            </Link>
          </div>
          {/* Said before anyone signs in, not buried in a settings page. */}
          <p className="notice muted">{t("home.hero.aiNote")}</p>
        </div>

        {/* Notation, not prose: the same reference form a real citation chip uses. */}
        <DocumentStage reference="p.4 / b-12" />
      </section>

      <section className="stack" aria-labelledby="landing-pipeline">
        <div className="section-head">
          <h2 id="landing-pipeline">{t("home.pipeline.title")}</h2>
          <p className="subtle">{t("home.pipeline.lead")}</p>
        </div>
        {/* Numbered because it genuinely is an ordered sequence and none of the
            steps is optional — the figure is a position, so it sits in the
            margin as reference matter rather than in a badge. */}
        <ol className="sequence">
          {pipeline.map((step, index) => (
            <li key={step}>
              <span className="sequence-figure" aria-hidden="true">
                {index + 1}
              </span>
              <span className="sequence-body">
                <span className="sequence-name">{t(`home.pipeline.${step}.title`)}</span>
                <span className="muted">{t(`home.pipeline.${step}.body`)}</span>
              </span>
            </li>
          ))}
        </ol>
      </section>

      <section className="stack" aria-labelledby="landing-principles">
        <div className="section-head">
          <h2 id="landing-principles">{t("home.principles.title")}</h2>
        </div>
        {/* Statements, not entry points: ruled rows rather than clickable cards. */}
        <dl className="ruled">
          {principles.map((item) => (
            <div key={item}>
              <dt>{t(`home.principles.${item}.title`)}</dt>
              <dd>{t(`home.principles.${item}.body`)}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section className="stack" aria-labelledby="landing-status">
        <div className="section-head">
          <h2 id="landing-status">{t("home.status.title")}</h2>
        </div>
        <p className="muted">{t("home.status.body")}</p>
      </section>
    </div>
  );
}
