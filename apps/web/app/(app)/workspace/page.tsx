import { ErrorPanel } from "@/components/Panels";
import { DocumentList } from "@/components/workspace/DocumentList";
import { Pipeline } from "@/components/workspace/Pipeline";
import { Uploader } from "@/components/workspace/Uploader";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { maxUploadBytes } from "@/lib/env";
import { i18n } from "@/lib/i18n";
import type { DocumentPage } from "@/lib/contracts";
import { notFound } from "next/navigation";

export const dynamic = "force-dynamic";

export default async function WorkspacePage() {
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  const viewer = await serverViewer();

  const result = await read<DocumentPage>(session, "/documents");

  return (
    <div className="stack">
      <div className="page-head">
        <h1>{t("workspace.title")}</h1>
        {/* An AI-produced result says so, on every authenticated surface. */}
        <p className="notice muted">{t("app.ai.disclosure")}</p>
      </div>

      {/* The library's state as a distribution across the pipeline. Four
          unrelated counters would say less: the pipeline is the product. */}
      {result.ok ? <Pipeline items={result.data.items} locale={locale} t={t} /> : null}

      {/* The flag hides a control the API would refuse anyway; it is not the control itself. */}
      {viewer?.can.upload ? <Uploader locale={locale} maxBytes={maxUploadBytes()} /> : null}

      <section className="stack-tight" aria-labelledby="library-title">
        <div className="section-head">
          <h2 id="library-title">{t("workspace.list.title")}</h2>
        </div>
        {result.ok ? (
          <DocumentList page={result.data} locale={locale} t={t} />
        ) : (
          <ErrorPanel error={result.error} t={t} />
        )}
      </section>
    </div>
  );
}
