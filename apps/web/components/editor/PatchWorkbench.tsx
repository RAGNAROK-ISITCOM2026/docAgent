"use client";

import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { SectionDiff } from "@/components/review/SectionDiff";
import { useWriteKey } from "@/hooks/use-write-key";
import { translator } from "@/lib/i18n/client";
import type { Locale } from "@/lib/i18n/config";
import { formatDateTime } from "@/lib/format";
import { asMessageKey } from "@/lib/sanitize";
import type {
  BlockDecision,
  Report,
  ReportHistory,
  ReportPatchRequest,
  ReportVersion,
} from "@/lib/contracts";

/**
 * The Editor's working area: accept or reject each section of the report, save the decisions as a
 * new version, and restore an earlier version.
 *
 * Both writes go through the BFF to `POST /reports/{run_id}/patch` and `/restore`
 * (`services/api/app/jobs/patches.py`). Neither carries text: a decision is accept/reject plus a
 * catalogue key, so the editor cannot put words or citations into the report. Versions are
 * append-only - a save is `head + 1`, a restore copies an earlier version forward - and a save
 * composed against a version that is no longer the head is a 409, shown as "the report moved on",
 * never merged. Decisions are not the run's review verdict; approval stays on the review page.
 */

type Marked = "accepted" | "rejected";

const SECTION_REASON: Record<Marked, string> = {
  accepted: "editor.section.accepted",
  rejected: "editor.section.rejected",
};
const PATCH_REASON = "editor.patch.reason.saved";
const RESTORE_REASON = "editor.restore.reason.requested";

type Feedback =
  | { kind: "none" }
  | { kind: "saved"; version: number }
  | { kind: "conflict" }
  | { kind: "error"; messageKey: string };

async function post(path: string, body: unknown): Promise<{ status: number; body: unknown }> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: response.status, body: await response.json().catch(() => null) };
}

function messageKeyOf(body: unknown): string {
  return typeof body === "object" && body !== null && "message_key" in body
    ? String((body as { message_key: unknown }).message_key)
    : "error.unexpected";
}

export function PatchWorkbench({
  runId,
  head,
  history,
  baseline,
  canPatch,
  locale,
}: {
  runId: string;
  head: ReportVersion;
  history: ReportHistory | null;
  baseline: Report | null;
  canPatch: boolean;
  locale: Locale;
}) {
  const t = translator(locale);
  const router = useRouter();
  const [draft, setDraft] = useState<ReadonlyMap<string, Marked>>(new Map());
  const [pending, setPending] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>({ kind: "none" });
  const [patchKey, rotatePatchKey] = useWriteKey();
  const [restoreKey, rotateRestoreKey] = useWriteKey();

  const saved = useMemo(() => {
    const map = new Map<string, BlockDecision>();
    for (const state of head.decisions ?? []) map.set(state.section_id, state.decision ?? "pending");
    return map;
  }, [head]);

  const effective = (sectionId: string): BlockDecision =>
    draft.get(sectionId) ?? saved.get(sectionId) ?? "pending";

  const sections = head.report.sections;
  const tally = useMemo(() => {
    const counts = { accepted: 0, rejected: 0, pending: 0 };
    for (const section of sections) {
      const decision = draft.get(section.section_id) ?? saved.get(section.section_id) ?? "pending";
      counts[decision] += 1;
    }
    return counts;
  }, [sections, draft, saved]);

  // Only real changes are sent: re-marking a section with the decision it already has is no-op.
  const changes = [...draft.entries()].filter(([id, decision]) => saved.get(id) !== decision);

  // Closing the tab with unsaved decisions would lose them without an error; the browser asks.
  useEffect(() => {
    if (changes.length === 0) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [changes.length]);

  const mark = (sectionId: string, decision: Marked) => {
    setFeedback({ kind: "none" });
    setDraft((previous) => new Map(previous).set(sectionId, decision));
  };

  async function save() {
    if (changes.length === 0) return;
    setPending(true);
    const body: ReportPatchRequest & { idempotency_key: string } = {
      base_version: head.version,
      decisions: changes.map(([section_id, decision]) => ({
        section_id,
        decision,
        reason_key: SECTION_REASON[decision],
      })),
      reason_key: PATCH_REASON,
      idempotency_key: patchKey(),
    };
    try {
      const result = await post(`/api/reports/${encodeURIComponent(runId)}/patch`, body);
      if (result.status === 201) {
        rotatePatchKey();
        setDraft(new Map());
        const version = (result.body as { version?: unknown } | null)?.version;
        setFeedback({ kind: "saved", version: typeof version === "number" ? version : head.version + 1 });
        router.refresh();
      } else if (result.status === 409) {
        setFeedback({ kind: "conflict" });
      } else {
        setFeedback({ kind: "error", messageKey: messageKeyOf(result.body) });
      }
    } catch {
      setFeedback({ kind: "error", messageKey: "error.unexpected" });
    } finally {
      setPending(false);
    }
  }

  async function restore(targetVersion: number) {
    setPending(true);
    setFeedback({ kind: "none" });
    try {
      const result = await post(`/api/reports/${encodeURIComponent(runId)}/restore`, {
        target_version: targetVersion,
        reason_key: RESTORE_REASON,
        idempotency_key: restoreKey(),
      });
      if (result.status === 201) {
        rotateRestoreKey();
        setDraft(new Map());
        const version = (result.body as { version?: unknown } | null)?.version;
        setFeedback({ kind: "saved", version: typeof version === "number" ? version : head.version + 1 });
        router.refresh();
      } else if (result.status === 409) {
        setFeedback({ kind: "conflict" });
      } else {
        setFeedback({ kind: "error", messageKey: messageKeyOf(result.body) });
      }
    } catch {
      setFeedback({ kind: "error", messageKey: "error.unexpected" });
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="stack-tight">
      <div className="section-head">
        <h3>{t("editor.patch.title")}</h3>
        <span className="subtle">
          {t("editor.patch.head", {
            version: String(head.version),
            origin: t(`editor.origin.${head.origin}`),
          })}
        </span>
      </div>
      <p className="muted">{t("editor.patch.lead")}</p>
      {!canPatch ? <p className="note">{t("editor.patch.readOnly")}</p> : null}

      {baseline !== null ? (
        <SectionDiff current={head.report} baseline={baseline} locale={locale} onDecide={mark} />
      ) : null}

      <ul className="stack-tight" aria-label={t("editor.patch.title")}>
        {sections.map((section) => {
          const titleKey = asMessageKey(section.title_key);
          const decision = effective(section.section_id);
          const unsaved = draft.has(section.section_id) && saved.get(section.section_id) !== decision;
          return (
            <li key={section.section_id} className="panel panel--sunken row">
              <span>
                <strong>{titleKey ? t(titleKey) : section.section_id}</strong>{" "}
                <span className="subtle" data-decision={decision}>
                  {t(`editor.patch.state.${decision}`)}
                  {unsaved ? ` · ${t("editor.patch.unsavedMark")}` : ""}
                </span>
              </span>
              {canPatch ? (
                <span className="row">
                  <button
                    type="button"
                    className="dga-button dga-button--ghost"
                    aria-pressed={decision === "accepted"}
                    disabled={pending}
                    onClick={() => mark(section.section_id, "accepted")}
                  >
                    {t("editor.patch.accept")}
                  </button>
                  <button
                    type="button"
                    className="dga-button dga-button--ghost"
                    aria-pressed={decision === "rejected"}
                    disabled={pending}
                    onClick={() => mark(section.section_id, "rejected")}
                  >
                    {t("editor.patch.reject")}
                  </button>
                </span>
              ) : null}
            </li>
          );
        })}
      </ul>

      {/* `aria-live`: the numbers change in response to a click and must be heard. */}
      <div className="panel panel--sunken stack-tight" aria-live="polite">
        <h3>{t("editor.patch.tally.title")}</h3>
        <dl className="audit-counters">
          <div>
            <dt>{t("editor.patch.tally.accepted")}</dt>
            <dd>{String(tally.accepted)}</dd>
          </div>
          <div>
            <dt>{t("editor.patch.tally.rejected")}</dt>
            <dd>{String(tally.rejected)}</dd>
          </div>
          <div>
            <dt>{t("editor.patch.tally.undecided")}</dt>
            <dd>{String(tally.pending)}</dd>
          </div>
        </dl>
        {changes.length > 0 ? (
          <p className="note note--warn">
            {t("editor.patch.unsaved", { count: String(changes.length) })}
          </p>
        ) : null}
        {canPatch ? (
          <div className="form-actions">
            <button
              type="button"
              className="dga-button dga-button--primary"
              disabled={pending || changes.length === 0}
              onClick={save}
            >
              {pending ? t("editor.patch.saving") : t("editor.patch.save")}
            </button>
          </div>
        ) : null}
        <p className="muted">{t("editor.patch.notReviewVerdict")}</p>
        <p role="status" aria-live="polite">
          {feedback.kind === "saved"
            ? t("editor.patch.saved", { version: String(feedback.version) })
            : null}
        </p>
        <p role="alert" className={feedback.kind === "conflict" || feedback.kind === "error" ? "dga-error-text" : ""}>
          {feedback.kind === "conflict"
            ? t("editor.patch.conflict")
            : feedback.kind === "error"
              ? t(feedback.messageKey)
              : null}
        </p>
      </div>

      <section className="stack-tight" aria-labelledby="editor-history-title">
        <div className="section-head">
          <h3 id="editor-history-title">{t("editor.history.title")}</h3>
        </div>
        {history === null ? (
          <p className="muted">{t("editor.history.unreadable")}</p>
        ) : (
          <div className="table-scroll">
            <table>
              <caption className="eval-table__caption">{t("editor.history.title")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("editor.history.column.version")}</th>
                  <th scope="col">{t("editor.history.column.origin")}</th>
                  <th scope="col">{t("editor.history.column.created")}</th>
                  <th scope="col">{t("editor.history.column.counts")}</th>
                  <th scope="col">
                    <span className="dga-visually-hidden">{t("editor.history.column.action")}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {[...(history.items ?? [])].reverse().map((item) => (
                  <tr key={item.version}>
                    <th scope="row">
                      v{item.version}
                      {item.version === history.head ? ` · ${t("editor.history.head")}` : ""}
                    </th>
                    <td>
                      {t(`editor.origin.${item.origin}`)}
                      {typeof item.restored_from === "number"
                        ? ` · ${t("editor.history.restoredFrom", { version: String(item.restored_from) })}`
                        : ""}
                    </td>
                    <td className="nowrap">{formatDateTime(locale, item.created_at)}</td>
                    <td>
                      {t("editor.history.counts", {
                        accepted: String(item.accepted_count ?? 0),
                        rejected: String(item.rejected_count ?? 0),
                        pending: String(item.pending_count ?? 0),
                      })}
                    </td>
                    <td>
                      {canPatch && item.version < history.head ? (
                        <button
                          type="button"
                          className="dga-button dga-button--ghost"
                          disabled={pending}
                          onClick={() => restore(item.version)}
                        >
                          {t("editor.history.restore", { version: String(item.version) })}
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
