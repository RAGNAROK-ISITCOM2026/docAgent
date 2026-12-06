import Link from "next/link";
import { notFound } from "next/navigation";
import { EmptyPanel, ErrorPanel } from "@/components/Panels";
import { AgentPanel } from "@/components/agents/AgentPanel";
import { PatchWorkbench } from "@/components/editor/PatchWorkbench";
import { QuarantineBanner } from "@/components/ui";
import { latestRunId } from "@/lib/bff/runs";
import { read, readWorkingReport, serverSession, serverViewer } from "@/lib/bff/server";
import { i18n, type Translate } from "@/lib/i18n";
import { formatDateTime, shortHash } from "@/lib/format";
import type {
  Document,
  DocumentVersion,
  Report,
  ReportHistory,
  ReportVersion,
  Run,
} from "@/lib/contracts";

/**
 * Editor.
 *
 * Three things the Spec-12 Editor is supposed to do, in three different states:
 *
 *  1. **Version history — works, when the document is readable.** `GET
 *     /documents/{document_id}/versions` is published and implemented, so the versions table is
 *     real data: version id, content hash, created at. While the document is held, the same
 *     read is *refused*, and that refusal is explained rather than rendered as a fault — see
 *     `VersionsSealed` below.
 *  2. **Per-section accept/reject — recorded.** The head report version and its history are read
 *     from `GET /reports/{run_id}/versions[/{version}]`; `PatchWorkbench` saves decisions through
 *     `POST /reports/{run_id}/patch`, which appends a new version (api-v1.yaml 1.4.0).
 *  3. **Report version restore — recorded.** `POST /reports/{run_id}/restore` copies an earlier
 *     report version forward as a new head; nothing is rewound.
 *
 * Which two reports to diff is addressed through `?run=` and `?baseline=`, both shape-validated.
 * Without `?run=`, the newest agent run on this document is used (`GET /jobs?document_id=`, see
 * `lib/bff/runs.ts`), the same resolution the reader uses. `?run=` also names the run the agent
 * panel in the margin reflects.
 */
export const dynamic = "force-dynamic";

/** Opaque ids, per ADR 0019: shape and length only, nothing parsed out of either. */
const ID = /^[A-Za-z0-9_.:-]{1,64}$/;

function queryId(value: string | string[] | undefined): string | null {
  return typeof value === "string" && ID.test(value) ? value : null;
}

/** The two `DocumentState` values in which the content, and so the version list, is sealed.
 *  Mirrors the reader surface's own test on the same field. */
function isHeld(state: Document["state"]): boolean {
  return state === "quarantined" || state === "scanning";
}

/**
 * Why the version history is not readable, in place of a red error card.
 *
 * The 404 from `GET /documents/{document_id}/versions` is **correct**: the read needs
 * `Action.VERSION_LIST` and `services/api/app/policy/acl.py:evaluate` refuses it while the
 * document is held, so the content stays sealed until a clean antivirus scan. Nothing here
 * tries to make that read succeed. The only defect was presenting a working policy decision as
 * a failure, with a correlation id as the whole explanation.
 *
 * `QuarantineBanner` is rendered for `scanning` **only**, and that asymmetry is deliberate. Its
 * `reason` is an assertion about *why* a document is held, and for `scanning` one of its five
 * reasons is provably the right one — the state *is* the antivirus scan. For `quarantined` the
 * `Document` schema publishes no reason (there is no field for it), so each of the five would
 * be a guess, and "Antivirus unavailable" is not something this app was told. So the reason is
 * withheld and said to be withheld, rather than invented.
 */
function VersionsSealed({ state, t }: { state: Document["state"]; t: Translate }) {
  return (
    <div className="gap stack-tight" role="note">
      <div className="section-head">
        <h3>{t("editor.versions.sealed.title")}</h3>
        <span className="meta-value state-text" data-state={state}>
          {t(`document.state.${state}`)}
        </span>
      </div>
      <p>{t("editor.versions.sealed.body")}</p>
      <p className="muted">{t("editor.versions.sealed.why")}</p>
      {state === "scanning" ? (
        <QuarantineBanner reason="scan_pending" />
      ) : (
        <p className="subtle">{t("editor.versions.sealed.reasonWithheld")}</p>
      )}
    </div>
  );
}

export default async function EditorPage({
  params,
  searchParams,
}: {
  params: Promise<{ documentId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { documentId } = await params;
  const query = await searchParams;
  const { locale, t } = await i18n();
  const session = await serverSession();
  if (session === null) notFound();
  if (!ID.test(documentId)) notFound();
  const viewer = await serverViewer();

  const runId = queryId(query["run"]) ?? (await latestRunId(session, documentId));
  const baselineId = queryId(query["baseline"]);

  const [document, versions, run, report, baseline] = await Promise.all([
    read<Document>(session, `/documents/${encodeURIComponent(documentId)}`),
    read<DocumentVersion[]>(session, `/documents/${encodeURIComponent(documentId)}/versions`),
    // The run itself, not just its report: the agent panel reflects `state`, `review_required`
    // and `tool_calls_used`, and a reload must show the state the API vouches for rather than
    // waiting for the first frame of a stream that may already be over.
    runId === null ? Promise.resolve(null) : read<Run>(session, `/runs/${encodeURIComponent(runId)}`),
    // The working copy while a review is pending: editing it is part of reaching the decision.
    runId === null ? Promise.resolve(null) : readWorkingReport(session, runId),
    baselineId === null
      ? Promise.resolve(null)
      : read<Report>(session, `/reports/${encodeURIComponent(baselineId)}`),
  ]);

  // The editable state: the report's version history and its head version, read only once the
  // run has a report. A failed history read still lets the head render; a failed head read falls
  // back to the error panel below.
  const runPath = runId === null ? null : `/reports/${encodeURIComponent(runId)}`;
  const history =
    runPath !== null && report?.ok ? await read<ReportHistory>(session, `${runPath}/versions`) : null;
  const head =
    runPath !== null && history?.ok
      ? await read<ReportVersion>(session, `${runPath}/versions/${String(history.data.head)}`)
      : null;

  // The contract returns a bare array for versions; a non-array upstream body yields no rows
  // rather than a crash, and the panel below then says the history is empty.
  const versionRows: DocumentVersion[] =
    versions.ok && Array.isArray(versions.data) ? versions.data : [];

  /**
   * The one new branch on this page, and it is narrow on purpose.
   *
   * A sealed version list is a 404 **and** a document whose state says it is held. Everything
   * else keeps `ErrorPanel` exactly as it was: a 500, a 403, a 404 on a document that is
   * `ready`, or a 404 we cannot classify because the document read itself failed. Widening this
   * to "404 means quarantine" would turn a deleted document and a broken route into a
   * reassuring explanation, which is the opposite of the fix.
   */
  const versionsSealed =
    !versions.ok && versions.error.status === 404 && document.ok && isHeld(document.data.state);

  return (
    <div className="stack">
      <div className="page-head motion-rise">
        <p className="page-eyebrow">
          <Link className="ref-link" href={`/workspace/${encodeURIComponent(documentId)}`}>
            {t("editor.backToDocument")}
          </Link>
        </p>
        <h1>{t("editor.title")}</h1>
        <p className="page-lead">{t("editor.lead")}</p>
        {document.ok ? (
          <div className="meta-row">
            <span className="meta-item">
              <span className="meta-label">{t("analysis.document.state")}</span>
              <span className="meta-value state-text" data-state={document.data.state}>
                {t(`document.state.${document.data.state}`)}
              </span>
            </span>
          </div>
        ) : null}
      </div>

      {/* An affordance note, not a gate: the API re-decides every write regardless. */}
      {viewer?.can.patch !== true ? <p className="note">{t("editor.editorOnly")}</p> : null}

      {/* Two columns: the work in the measure, the agents in the margin. This reuses the
          reader's own grid rather than declaring a second one — same breakpoint, same sticky
          aside, same RTL behaviour, and it already collapses to one column in print. */}
      <div className="reader">
        <div className="reader-main">
          <section className="stack-tight" aria-labelledby="editor-versions-title">
            <div className="section-head">
              <h2 id="editor-versions-title">{t("editor.versions.title")}</h2>
              {/* The count is only shown when the list was actually read. A refused or failed read
                  rendered as "(0)" is a claim that this document has no versions. */}
              {versions.ok ? <span className="num">{String(versionRows.length)}</span> : null}
            </div>

            {versionsSealed && document.ok ? (
              <VersionsSealed state={document.data.state} t={t} />
            ) : !versions.ok ? (
              <ErrorPanel error={versions.error} t={t} />
            ) : versionRows.length === 0 ? (
              <EmptyPanel
                title={t("editor.versions.none.title")}
                body={t("editor.versions.none.body")}
              />
            ) : (
              <div className="table-scroll">
                <table>
                  <caption className="eval-table__caption">{t("editor.versions.title")}</caption>
                  <thead>
                    <tr>
                      <th scope="col">{t("editor.versions.column.version")}</th>
                      <th scope="col">{t("editor.versions.column.hash")}</th>
                      <th scope="col">{t("editor.versions.column.created")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {versionRows.map((version) => (
                      <tr key={version.version_id}>
                        <th scope="row">
                          <code>{version.version_id}</code>
                        </th>
                        {/* Truncated: enough to compare two versions by eye, short enough to read.
                            `shortHash` returns "" for a digest that is not the contract's shape, so
                            a malformed hash shows blank rather than as a plausible one. */}
                        <td>
                          <code>{shortHash(version.content_hash)}</code>
                        </td>
                        <td className="nowrap">{formatDateTime(locale, version.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="stack-tight" aria-labelledby="editor-diff-title">
            <div className="section-head">
              <h2 id="editor-diff-title">{t("editor.diff.title")}</h2>
            </div>

            {runId === null ? (
              // Not an error: the surface has to be told which run's report to work on, and it says
              // how rather than guessing one and presenting the guess as the document's state.
              <EmptyPanel title={t("editor.diff.noRun.title")} body={t("editor.diff.noRun.body")} />
            ) : report !== null && !report.ok && report.error.status === 404 ? (
              // A run that has produced no report is not an error, and rendering "Ressource
              // introuvable" with a correlation id sent the reader hunting for a fault that does
              // not exist. The run is real — it is named in the address and reads 200 — it simply
              // has nothing to diff yet, which is what the empty panel says.
              <EmptyPanel
                title={t("editor.diff.noReport.title")}
                body={t("editor.diff.noReport.body")}
              />
            ) : report !== null && !report.ok ? (
              <ErrorPanel error={report.error} t={t} />
            ) : report !== null && head !== null && !head.ok ? (
              <ErrorPanel error={head.error} t={t} />
            ) : report !== null && history !== null && !history.ok ? (
              <ErrorPanel error={history.error} t={t} />
            ) : report !== null && runId !== null && head?.ok ? (
              <>
                {baselineId !== null && baseline !== null && !baseline.ok ? (
                  // The baseline failed while the current report read fine: the diff still renders
                  // against "no baseline", and the failure is disclosed rather than looking like a
                  // report with no changes in it.
                  <p className="note note--warn">{t("editor.diff.baselineUnreadable")}</p>
                ) : null}
                <PatchWorkbench
                  runId={runId}
                  head={head.data}
                  history={history?.ok ? history.data : null}
                  baseline={baseline?.ok ? baseline.data : null}
                  canPatch={viewer?.can.patch === true}
                  locale={locale}
                />
              </>
            ) : null}
          </section>
        </div>

        {/* The margin. `run` is the authorised read, not the query value: a run id in the URL
            that the API would not hand over does not become a live panel. */}
        <AgentPanel locale={locale} runId={runId} run={run?.ok ? run.data : null} />
      </div>
    </div>
  );
}
