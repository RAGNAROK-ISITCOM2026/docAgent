import type { ExportFormat } from "@/components/review/ExportForm";
import type { ExportTheme, JobRequest, Provenance } from "@/lib/contracts";
import type { HelpTopic } from "./helpTopics";

/**
 * The floating assistant's state, as pure functions — so the rules that matter can be tested
 * without a browser:
 *
 * 1. **An action runs only after a confirm click.** A guided action enters the conversation as
 *    a `pending` proposal. `confirmProposal` is the only function that hands an action back to
 *    be executed, it does so once, and only for a proposal that is still pending.
 * 2. **A chat message is the user's words.** `chatRequestBody` (chatProtocol.ts) takes the typed
 *    text, the conversation, the document it was typed on and the key, and nothing else.
 * 3. **Nothing is persisted.** These are values in React state. Nothing here reads or writes
 *    storage, logs, or sends a request.
 *
 * The assistant acts with the signed-in user's permissions through the BFF routes they can
 * already call. There is deliberately no action that approves or rejects a review, writes an
 * admin route, or changes a provider: the vocabulary below cannot express one.
 */

/** Opaque ids, ADR 0019 — the same alphabet the BFF re-validates. */
const RESOURCE_ID = /^[A-Za-z0-9_.:-]{1,64}$/;

export const NAV_PLACES = ["workspace", "review", "privacy", "admin"] as const;
export type NavPlace = (typeof NAV_PLACES)[number];

export const NAV_HREF: Record<NavPlace, string> = {
  workspace: "/workspace",
  review: "/review",
  privacy: "/privacy",
  admin: "/admin",
};

export type GuidedAction =
  | { readonly kind: "analyse"; readonly documentId: string }
  | { readonly kind: "openReview"; readonly documentId: string }
  /**
   * `runId` is always concrete: it is resolved *before* the confirm card is shown, the card
   * names it, and the export is made of exactly that run. A run looked up after the click would
   * be a run the user never saw.
   */
  | {
      readonly kind: "export";
      readonly runId: string;
      readonly format: ExportFormat;
      readonly theme: ExportTheme;
    }
  | { readonly kind: "navigate"; readonly place: NavPlace }
  /** Proposed by an AI reply that names a run: navigation only, to that run's review page. */
  | { readonly kind: "openRunReview"; readonly runId: string }
  /** Proposed by an AI reply (`navigate` to `editor`): the open document's Editor. */
  | { readonly kind: "openEditor"; readonly documentId: string };

/**
 * What a chip offers. Identical to a `GuidedAction` except export, which is offered without a
 * run: clicking it resolves the run first and only then proposes a concrete export to confirm.
 */
export type ActionOffer = Exclude<GuidedAction, { kind: "export" }> | { readonly kind: "export" };

/** `waiting` until the message is terminal; `refused` and `timeout` are the chat's own ends. */
export type AiStatus = "waiting" | "answered" | "failed" | "unavailable" | "refused" | "timeout";

export type ProposalStatus = "pending" | "running" | "done" | "cancelled" | "failed";

/** Where a settled action leads: a catalogue key for the label and a same-origin path. */
export type ActionResult = { readonly labelKey: string; readonly href: string };

export type ChatEntry =
  | { readonly id: string; readonly kind: "user"; readonly text: string }
  | { readonly id: string; readonly kind: "guide"; readonly topic: HelpTopic }
  /**
   * The AI's answer to one user message, from `waiting` (typing indicator) to a terminal state.
   * `question` is kept only so the guide can offer a matching topic if the AI is unavailable;
   * it is never sent again. `reply.text` is model output, already sanitised by chatProtocol.
   */
  | {
      readonly id: string;
      readonly kind: "ai";
      readonly status: AiStatus;
      readonly question: string;
      readonly text: string | null;
      readonly citations: readonly Provenance[];
      readonly modelId: string | null;
      readonly errorCode: string | null;
      readonly messageKey: string | null;
    }
  | {
      readonly id: string;
      readonly kind: "proposal";
      readonly action: GuidedAction;
      readonly status: ProposalStatus;
      readonly messageKey: string | null;
      readonly result: ActionResult | null;
    }
  | { readonly id: string; readonly kind: "run"; readonly runId: string; readonly documentId: string }
  | { readonly id: string; readonly kind: "error"; readonly messageKey: string }
  /** A new conversation started because the document changed. Earlier entries stay visible. */
  | { readonly id: string; readonly kind: "divider" };

/**
 * What the current page is about. Only well-formed ids are kept.
 *
 * `runId` comes from a path that *is* a run (`/review/{runId}`, `/runs/{runId}`). A document
 * page's `?run=` is kept apart as `documentRunParam`: it is a query parameter anyone can put in
 * a link, so it is only a candidate, accepted by `chooseExportRun` when the document's own job
 * list shows it is an agent run of this document.
 */
export type RouteContext = {
  readonly documentId: string | null;
  readonly runId: string | null;
  readonly documentRunParam: string | null;
};

function segmentId(segment: string | undefined): string | null {
  if (segment === undefined) return null;
  let decoded: string;
  try {
    decoded = decodeURIComponent(segment);
  } catch {
    return null;
  }
  return RESOURCE_ID.test(decoded) ? decoded : null;
}

/** `/workspace/{documentId}` names a document; `/review/{runId}` and `/runs/{runId}` name a run. */
export function routeContext(pathname: string | null, search = ""): RouteContext {
  const parts = (pathname ?? "").split("/").filter((part) => part.length > 0);
  const [section, id] = parts;
  if (parts.length === 2 && section === "workspace") {
    const run = new URLSearchParams(search).get("run");
    return {
      documentId: segmentId(id),
      runId: null,
      documentRunParam: run !== null && RESOURCE_ID.test(run) ? run : null,
    };
  }
  if (parts.length === 2 && (section === "review" || section === "runs")) {
    return { documentId: null, runId: segmentId(id), documentRunParam: null };
  }
  return { documentId: null, runId: null, documentRunParam: null };
}

/** The agent runs of a `GET /api/jobs?document_id=` answer, newest first, shape-checked. */
function agentRunIds(body: unknown): string[] {
  if (typeof body !== "object" || body === null) return [];
  const items = (body as { items?: unknown }).items;
  if (!Array.isArray(items)) return [];
  const runs: string[] = [];
  for (const item of items) {
    if (typeof item !== "object" || item === null) continue;
    const job = item as { kind?: unknown; run_id?: unknown };
    if (job.kind !== "agent") continue;
    if (typeof job.run_id === "string" && RESOURCE_ID.test(job.run_id)) runs.push(job.run_id);
  }
  return runs;
}

/**
 * The run a document page's export proposal names, from that document's own job list.
 *
 * The page shows its `?run=` run when there is one, and the newest run otherwise
 * (`lib/bff/runs.ts`), so the proposal follows the same rule — but `?run=` is accepted only when
 * the job list (tenant-scoped upstream, gated on the document being readable) shows it is an
 * agent run *of this document*. A crafted link naming some other run falls back to the newest.
 */
export function chooseExportRun(jobPage: unknown, documentRunParam: string | null): string | null {
  const runs = agentRunIds(jobPage);
  if (documentRunParam !== null && runs.includes(documentRunParam)) return documentRunParam;
  return runs[0] ?? null;
}

/** A run id short enough for a card, long enough to tell two runs apart. */
export function shortRunId(runId: string): string {
  return runId.length > 14 ? `${runId.slice(0, 12)}\u2026` : runId;
}

/** "Start an analysis": the same request as the document page's Run button — no subject. */
export function analysisJobBody(
  documentId: string,
  idempotencyKey: string,
): JobRequest & { readonly idempotency_key: string } {
  return { kind: "agent", document_id: documentId, idempotency_key: idempotencyKey };
}

/** The newest agent run in a `GET /api/jobs` answer (newest first), or `null`. */
export function latestAgentRunId(body: unknown): string | null {
  return agentRunIds(body)[0] ?? null;
}

/** A string id field of a BFF answer (`run_id`, `job_id`), shape-checked, or `null`. */
export function idField(body: unknown, field: "run_id" | "job_id"): string | null {
  if (typeof body !== "object" || body === null) return null;
  const value = (body as Record<string, unknown>)[field];
  return typeof value === "string" && RESOURCE_ID.test(value) ? value : null;
}

/**
 * The BFF's `message_key` is `error.<code>` (`lib/bff/errors.ts`), and contract error codes
 * carry `_` (`authorization_denied`), so `asMessageKey` — the contract's report-key pattern,
 * which forbids `_` — would turn every refusal into "unexpected error". This is the key alphabet
 * `lib/agui.ts` already admits for catalogue keys.
 */
const MESSAGE_KEY = /^[a-z0-9._]{1,128}$/;

/** The catalogue key of a refusal (a 403 included). Upstream text never reaches the screen. */
export function refusalKey(body: unknown): string {
  if (typeof body !== "object" || body === null) return "error.unexpected";
  const key = (body as { message_key?: unknown }).message_key;
  return typeof key === "string" && MESSAGE_KEY.test(key) ? key : "error.unexpected";
}

// ---------------------------------------------------------------- the confirm gate

export function proposeAction(
  entries: readonly ChatEntry[],
  id: string,
  action: GuidedAction,
): readonly ChatEntry[] {
  return [
    ...entries,
    { id, kind: "proposal", action, status: "pending", messageKey: null, result: null },
  ];
}

/**
 * The one way an action leaves the conversation to be executed. Returns it only for a proposal
 * that is pending (or failed, for an explicit retry click), and marks it running in the same
 * step, so a second click or a stale handler gets `null` and the action cannot fire twice.
 */
export function confirmProposal(
  entries: readonly ChatEntry[],
  id: string,
): { readonly entries: readonly ChatEntry[]; readonly action: GuidedAction | null } {
  const target = entries.find((entry) => entry.id === id);
  if (
    target === undefined ||
    target.kind !== "proposal" ||
    (target.status !== "pending" && target.status !== "failed")
  ) {
    return { entries, action: null };
  }
  return {
    entries: entries.map((entry) =>
      entry.id === id && entry.kind === "proposal" ? { ...entry, status: "running" } : entry,
    ),
    action: target.action,
  };
}

/** Cancels a pending proposal. A running or settled one is left as it is. */
export function cancelProposal(entries: readonly ChatEntry[], id: string): readonly ChatEntry[] {
  return entries.map((entry) =>
    entry.id === id && entry.kind === "proposal" && entry.status === "pending"
      ? { ...entry, status: "cancelled" }
      : entry,
  );
}

/** Edits the choices of a pending export proposal (format, theme) before it is confirmed. */
export function updateExportChoice(
  entries: readonly ChatEntry[],
  id: string,
  choice: { readonly format?: ExportFormat; readonly theme?: ExportTheme },
): readonly ChatEntry[] {
  return entries.map((entry) => {
    if (entry.id !== id || entry.kind !== "proposal" || entry.status !== "pending") return entry;
    if (entry.action.kind !== "export") return entry;
    return { ...entry, action: { ...entry.action, ...choice } };
  });
}

export function settleProposal(
  entries: readonly ChatEntry[],
  id: string,
  outcome:
    | { readonly ok: true; readonly result: ActionResult | null }
    | { readonly ok: false; readonly messageKey: string },
): readonly ChatEntry[] {
  return entries.map((entry) => {
    if (entry.id !== id || entry.kind !== "proposal") return entry;
    return outcome.ok
      ? { ...entry, status: "done", result: outcome.result, messageKey: null }
      : { ...entry, status: "failed", result: null, messageKey: outcome.messageKey };
  });
}

/** The catalogue key naming an action, for its chip and its confirm card. */
export function actionLabelKey(action: ActionOffer): string {
  return action.kind === "navigate"
    ? `agentDot.action.navigate.${action.place}`
    : `agentDot.action.${action.kind}`;
}

type AiEntry = Extract<ChatEntry, { kind: "ai" }>;

/** Updates one AI entry in place; everything else, and the question it answers, is untouched. */
export function updateAiEntry(
  entries: readonly ChatEntry[],
  id: string,
  patch: Partial<Omit<AiEntry, "id" | "kind" | "question">>,
): readonly ChatEntry[] {
  return entries.map((entry) =>
    entry.id === id && entry.kind === "ai" ? { ...entry, ...patch } : entry,
  );
}
