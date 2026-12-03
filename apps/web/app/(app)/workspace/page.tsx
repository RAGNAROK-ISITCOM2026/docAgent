import type { CSSProperties } from "react";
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

  const canUpload = viewer?.can.upload === true;
  const rise = (i: number) => ({ "--i": i }) as CSSProperties;

  return (
    <div className="stack">
      <div className="page-head motion-rise" style={rise(0)}>
        <div className="page-head-row">
          <div className="page-head-text">
            <h1>{t("workspace.title")}</h1>
            {/* The AI disclosure stands in the rail on every authenticated surface; the lede
                here says what the page is for. */}
            {canUpload ? <p className="page-lead">{t("workspace.list.empty.body")}</p> : null}
          </div>
          {canUpload ? (
            <div className="page-actions">
              <a className="dga-button dga-button--primary" href="#upload-title">
                <svg
                  className="dga-icon"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  aria-hidden="true"
                  focusable="false"
                >
                  <path d="M12 5v14M5 12h14" />
                </svg>
                {t("workspace.upload.title")}
              </a>
            </div>
          ) : null}
        </div>
      </div>

      {/* The library's state as a distribution across the pipeline. Four
          unrelated counters would say less: the pipeline is the product. */}
      {result.ok ? <Pipeline items={result.data.items} locale={locale} t={t} /> : null}

      <div className="split">
        <section
          className="split-main stack-tight motion-rise"
          style={rise(2)}
          aria-labelledby="library-title"
        >
          <div className="section-head">
            <h2 id="library-title">{t("workspace.list.title")}</h2>
          </div>
          {result.ok ? (
            <DocumentList page={result.data} locale={locale} t={t} />
          ) : (
            <ErrorPanel error={result.error} t={t} />
          )}
        </section>

        {/* The flag hides a control the API would refuse anyway; it is not the control itself. */}
        {canUpload ? (
          <div className="split-aside motion-rise" style={rise(3)}>
            <Uploader locale={locale} maxBytes={maxUploadBytes()} />
          </div>
        ) : null}
      </div>
    </div>
  );
}
