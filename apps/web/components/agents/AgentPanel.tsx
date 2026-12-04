import { EmptyPanel } from "@/components/Panels";
import { LiveRunPipeline } from "./LiveRunPipeline";
import { PipelineList } from "./PipelineList";
import { PIPELINE_NODES, WORKFLOW_NAMES, WORKFLOW_STEPS, workflowAgents } from "./pipeline";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import type { Run } from "@/lib/contracts";

/**
 * The editor's margin: who the agents are, what each one does, and — when a run is named —
 * where that run actually got to.
 *
 * **How the two branches are chosen, and why there is no third.**
 *
 *  - `runId === null`: no run is addressed in this URL, so the panel renders the graph as a map
 *    and says *no run in progress*. It does **not** go looking for "the latest run for this
 *    document": `Job` carries `run_id` but no `document_id` and `/jobs` takes no filter, so any
 *    such run would be a guess, and a guessed run presented as this document's state is worse
 *    than no run at all. The reader surface made the same decision for the same reason.
 *  - `runId !== null` and `run === null`: a run *is* named and `GET /runs/{run_id}` did not
 *    answer. The map still renders, with the failure stated. A live panel with no state in it
 *    would read as "nothing has happened yet", which is a claim about the run.
 *  - `run !== null`: `LiveRunPipeline` takes over and reflects the stream.
 *
 * The panel is a reading surface. It starts nothing and stops nothing, and it says so, because
 * a control that appears to act without acting is worse than its absence — the same line the
 * version-restore block and `PatchWorkbench` already hold on this page.
 */
export function AgentPanel({
  locale,
  runId,
  run,
}: {
  locale: Locale;
  runId: string | null;
  run: Run | null;
}) {
  const t = translator(locale);

  return (
    <aside className="aside-panel agents-panel" aria-labelledby="agents-title">
      <div className="stack-tight">
        <h2 className="aside-title" id="agents-title">
          {t("agents.panel.title")}
        </h2>
        <p className="muted">{t("agents.panel.lead")}</p>
        <p className="subtle">{t("agents.readOnly")}</p>
      </div>

      <section className="stack-tight" aria-labelledby="agents-nodes-title">
        <div className="section-head">
          <h3 id="agents-nodes-title">{t("agents.nodes.title")}</h3>
          <span className="num">{String(PIPELINE_NODES.length)}</span>
        </div>
        <p className="muted">{t("agents.nodes.lead")}</p>

        {run !== null ? (
          <LiveRunPipeline run={run} locale={locale} />
        ) : (
          <>
            {runId === null ? (
              <>
                <EmptyPanel title={t("agents.noRun.title")} body={t("agents.noRun.body")} />
                <p className="subtle">{t("agents.noRun.howTo")}</p>
              </>
            ) : (
              <div className="gap stack-tight" role="note">
                <p>
                  <strong>{t("agents.unreadable.title")}</strong>
                </p>
                <p>{t("agents.unreadable.body")}</p>
              </div>
            )}
            {/* `overlay={null}`: a map, not a stalled run. No node carries a state. */}
            <PipelineList t={t} overlay={null} />
          </>
        )}
      </section>

      <section className="stack-tight" aria-labelledby="agents-workflows-title">
        <div className="section-head">
          <h3 id="agents-workflows-title">{t("agents.workflows.title")}</h3>
          <span className="num">{String(WORKFLOW_NAMES.length)}</span>
        </div>
        <p className="muted">{t("agents.workflows.lead")}</p>
        <dl className="agents-workflows">
          {WORKFLOW_NAMES.map((workflow) => {
            const agents = workflowAgents(workflow);
            return (
              <div key={workflow}>
                <dt>{t(`agents.workflow.${workflow}.title`)}</dt>
                <dd className="stack-tight">
                  <p className="muted">{t(`agents.workflow.${workflow}.body`)}</p>
                  <p className="agents-node__tags">
                    <span className="meta-label">{t("agents.workflow.agentsLabel")}</span>
                    {agents.length === 0 ? (
                      <span className="agents-tag">{t("agents.workflow.noAgents")}</span>
                    ) : (
                      agents.map((role) => (
                        <span className="agents-tag" key={role}>
                          {t(`agents.role.${role}`)}
                        </span>
                      ))
                    )}
                  </p>
                  {/* Ordered, because the order is the workflow. Labelled rather than left to a
                      visual reading, so it is a named list to a screen reader too. */}
                  <ol className="agents-chain" aria-label={t("agents.workflow.stepsLabel")}>
                    {WORKFLOW_STEPS[workflow].map((step) => (
                      <li key={step}>{t(`agents.node.${step}.title`)}</li>
                    ))}
                  </ol>
                </dd>
              </div>
            );
          })}
        </dl>
      </section>

      <section className="stack-tight" aria-labelledby="agents-decision-title">
        <div className="section-head">
          <h3 id="agents-decision-title">{t("agents.decision.title")}</h3>
        </div>
        <p className="muted">{t("agents.decision.body")}</p>
        <p className="muted">{t("agents.decision.limits")}</p>
      </section>
    </aside>
  );
}
