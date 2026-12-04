import { PIPELINE_NODES, nodeRunState, type RunOverlay } from "./pipeline";
import type { Translate } from "@/lib/i18n/client";

/**
 * The thirteen nodes, as an ordered list.
 *
 * An `<ol>` and not a diagram, deliberately: the sequence has to be readable by a screen reader
 * as a list, so the order is carried by the markup and the ordinal in the margin is decorative
 * (`aria-hidden`). Every state word comes from the catalogue, so colour is never the only thing
 * that says what a state is.
 *
 * `overlay === null` is the no-run case and it renders **no state column at all**. That is the
 * difference between a map and a progress bar: with no run there is nothing to be pending, so
 * nothing claims to be. See `pipeline.ts` on why a node the stream never named is
 * `not_reported` rather than `pending` when there *is* a run.
 *
 * No directive: rendered from a server component in the no-run branch and from a client
 * component in the live one. It fetches nothing and holds no state either way.
 */
export function PipelineList({ t, overlay }: { t: Translate; overlay: RunOverlay | null }) {
  return (
    <ol className="agents-nodes">
      {PIPELINE_NODES.map((node, index) => {
        const state = nodeRunState(overlay, node.name);
        return (
          <li className="agents-node" key={node.name} data-kind={node.kind}>
            <span className="agents-node__ordinal" aria-hidden="true">
              {index + 1}
            </span>
            <div className="agents-node__main">
              <p className="agents-node__head">
                <span className="agents-node__name">{t(`agents.node.${node.name}.title`)}</span>
                {state === null ? null : (
                  <span className="agents-state" data-state={state}>
                    {t(`agents.state.${state}`)}
                  </span>
                )}
              </p>
              <p className="muted">{t(`agents.node.${node.name}.body`)}</p>
              <p className="agents-node__tags">
                {/* A node with no contracted agent is the orchestrator calling a port. Saying
                    "orchestrator" is the fact; naming an agent would invent a role. */}
                <span className="agents-tag">
                  {t(`agents.role.${node.role ?? "orchestrator"}`)}
                </span>
                <span className="agents-tag agents-tag--kind">{t(`agents.kind.${node.kind}`)}</span>
                {/* The registry key, so a reader can line this row up with a step id in a log.
                    It is a system identifier and carries nothing from a document. */}
                <code className="agents-node__key">{node.name}</code>
              </p>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
