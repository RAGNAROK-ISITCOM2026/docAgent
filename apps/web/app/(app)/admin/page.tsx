import { notFound } from "next/navigation";
import { ErrorPanel } from "@/components/Panels";
import { CorpusPanel } from "@/components/admin/CorpusPanel";
import { ModelRegistry } from "@/components/admin/ModelRegistry";
import { ProviderPanel, type ProviderSummary } from "@/components/admin/ProviderPanel";
import { read, serverSession, serverViewer } from "@/lib/bff/server";
import { defaultCorpusId } from "@/lib/env";
import { i18n } from "@/lib/i18n";
import type { CorpusMappingPage, ModelEntry } from "@/lib/contracts";

export const dynamic = "force-dynamic";

/**
 * The contract publishes no provider-list endpoint — only `PUT`/`DELETE` on a named provider, and
 * a read of the model registry. So the set of providers is derived from the registry rather than
 * invented: a provider nobody has a model for is a provider there is nothing to activate for.
 */
function providersFrom(entries: readonly ModelEntry[]): readonly ProviderSummary[] {
  const byId = new Map<
    string,
    { count: number; region: string | null; retention: number | null }
  >();
  for (const entry of entries) {
    const current = byId.get(entry.provider_id);
    byId.set(entry.provider_id, {
      count: (current?.count ?? 0) + 1,
      // First declared value wins; this only seeds the form, and the operator confirms it.
      region: current?.region ?? entry.governance?.region ?? null,
      retention: current?.retention ?? entry.governance?.retention_days ?? null,
    });
  }
  return [...byId.entries()]
    .map(([providerId, value]) => ({
      providerId,
      modelCount: value.count,
      region: value.region,
      retentionDays: value.retention,
    }))
    .sort((a, b) => a.providerId.localeCompare(b.providerId));
}

/**
 * Admin & Integrations.
 *
 * This is the surface that makes the product usable at all: until a corpus is mapped to a
 * document type, `resolve_document_type` raises `corpus_blocked` and every upload is refused.
 * Mapping one lifts that refusal without weakening the legal-basis gate behind it.
 *
 * Both reads happen here through `read()` rather than through this app's own `/api` routes — a
 * page fetching its own route handler is a second hop with a second identity read for no gain.
 * They are issued together because neither depends on the other.
 */
export default async function AdminPage() {
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  const viewer = await serverViewer();

  // An affordance, not the control: the API requires `tenant_admin` plus the permission and
  // answers 403 regardless. Saying so up front is kinder than three panels that each fail.
  if (viewer?.can.admin !== true) {
    return (
      <div className="stack">
        <div className="page-head motion-rise">
          <h1>{t("admin.title")}</h1>
          <p className="page-lead">{t("admin.intro")}</p>
        </div>
        <div className="state-card" role="status">
          <p className="state-card__title">{t("admin.forbidden.title")}</p>
          <p className="muted">{t("admin.forbidden.body")}</p>
        </div>
      </div>
    );
  }

  const [corpora, models] = await Promise.all([
    read<CorpusMappingPage>(session, "/admin/corpora"),
    read<ModelEntry[]>(session, "/admin/models"),
  ]);

  const entries = models.ok ? (models.data ?? []) : [];

  return (
    <div className="stack">
      <div className="page-head motion-rise">
        <h1>{t("admin.title")}</h1>
        <p className="page-lead">{t("admin.intro")}</p>
      </div>

      {corpora.ok ? (
        <CorpusPanel
          mappings={corpora.data?.items ?? []}
          defaultCorpus={defaultCorpusId()}
          locale={locale}
        />
      ) : (
        <ErrorPanel error={corpora.error} t={t} />
      )}

      {models.ok ? (
        <ModelRegistry entries={entries} locale={locale} t={t} />
      ) : (
        <ErrorPanel error={models.error} t={t} />
      )}

      {/* Rendered only when the registry was readable: a provider list derived from a failed read
          would be an empty list presented as a fact about the tenant. */}
      {models.ok ? <ProviderPanel providers={providersFrom(entries)} locale={locale} /> : null}
    </div>
  );
}
