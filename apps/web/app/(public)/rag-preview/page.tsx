import { notFound } from "next/navigation";
import { EvidenceCard } from "@/components/ui";
import { isDevelopment } from "@/lib/env";
import { SYNTHETIC_EVIDENCE } from "@/lib/rag-preview";
import { i18n } from "@/lib/i18n";

export const dynamic = "force-dynamic";

export default async function RagPreviewPage() {
  if (!isDevelopment()) notFound();

  const { t } = await i18n();
  const { chunk, score } = SYNTHETIC_EVIDENCE;

  return (
    <article className="stack prose">
      <header className="page-head">
        <p className="page-eyebrow">{t("rag.preview.eyebrow")}</p>
        <h1>{t("rag.preview.title")}</h1>
      </header>

      <p className="notice" role="note">
        {t("rag.preview.boundary")}
      </p>

      <section className="panel stack-tight" aria-labelledby="rag-preview-evidence">
        <h2 id="rag-preview-evidence">{t("rag.preview.evidence")}</h2>
        <EvidenceCard
          provenance={chunk.provenance}
          passage={chunk.text}
          score={score}
          scoreLabel={t("rag.preview.scoreDemo", { score: score.toFixed(2) })}
        />
        <p className="muted">{t("rag.preview.citationDisabled")}</p>
      </section>
    </article>
  );
}
