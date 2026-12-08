import { strict as assert } from "node:assert";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { MAX_SUBJECT } from "../components/reader/blockScope.ts";
import {
  NAV_PLACES,
  analysisJobBody,
  canAskFromEntry,
  cancelProposal,
  chooseExportRun,
  confirmProposal,
  idField,
  latestAgentRunId,
  proposeAction,
  questionJobBody,
  refusalKey,
  routeContext,
  settleProposal,
  shortRunId,
  updateExportChoice,
  type ChatEntry,
  type GuidedAction,
} from "../components/assistant/guidedActions.ts";
import {
  HELP_TOPICS,
  matchHelpTopic,
  normalizeForMatch,
} from "../components/assistant/helpTopics.ts";
import { EXPORT_THEME_VALUES } from "../lib/contracts.ts";

const read = (file: string): string => readFileSync(new URL(`../${file}`, import.meta.url), "utf8");

/** Source with comments removed, so a rule is asserted about code, not about its prose. */
const code = (file: string): string =>
  read(file)
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:"'`\\])\/\/.*$/gm, "$1");

const catalog = (locale: string): Record<string, string> => JSON.parse(read(`messages/${locale}.json`));

const RUN_ID = `run-${"a1b2c3d4".repeat(4)}`;
const DOC_ID = "doc-0001";

// ------------------------------------------------------------ keyword matching

test("English help questions reach the right topic", () => {
  const cases: [string, string][] = [
    ["How do I upload a file?", "upload"],
    ["Why is my document stuck in quarantine", "upload"],
    ["Can you summarise this contract", "ask"],
    ["why is the answer waiting for review?", "review"],
    ["how do I restore an older version", "editor"],
    ["export to PDF", "export"],
    ["delete my personal data", "privacy"],
    ["configure a provider", "admin"],
  ];
  for (const [typed, topic] of cases) assert.equal(matchHelpTopic(typed, "en"), topic, typed);
});

test("French help questions reach the right topic, accents or not", () => {
  const cases: [string, string][] = [
    ["Comment téléverser un fichier ?", "upload"],
    ["TELEVERSER UN DOCUMENT", "upload"],
    ["Pouvez-vous résumer ce contrat ?", "ask"],
    ["Pourquoi la réponse attend une relecture ?", "review"],
    ["Comment restaurer une version ?", "editor"],
    ["exporter le rapport en PDF", "export"],
    ["effacer mes données personnelles", "privacy"],
    ["configurer un fournisseur", "admin"],
  ];
  for (const [typed, topic] of cases) assert.equal(matchHelpTopic(typed, "fr"), topic, typed);
});

test("Arabic help questions reach the right topic, with attached articles and harakat", () => {
  const cases: [string, string][] = [
    ["كيف أرفع ملفًا؟", "upload"],
    ["تلخيص هذا العقد", "ask"],
    ["لماذا تنتظر الإجابة المراجعة؟", "review"],
    ["مُرَاجَعَة", "review"],
    ["استعادة نسخة سابقة", "editor"],
    ["كيف أصدّر التقرير بصيغة PDF", "export"],
    ["حذف بياناتي الشخصية", "privacy"],
    ["تفعيل مزود النماذج", "admin"],
  ];
  for (const [typed, topic] of cases) assert.equal(matchHelpTopic(typed, "ar"), topic, typed);
});

test("another locale's words still find a topic when the interface locale's do not", () => {
  assert.equal(matchHelpTopic("upload a file", "ar"), "upload");
  assert.equal(matchHelpTopic("téléverser", "en"), "upload");
});

test("text that matches nothing, and empty text, match no topic", () => {
  for (const typed of ["", "   ", "bonjour", "hello there", "?!", "مرحبا"]) {
    assert.equal(matchHelpTopic(typed, "fr"), null, JSON.stringify(typed));
  }
});

test("a latin keyword matches a word start, not the middle of another word", () => {
  // `art` is not a keyword, but `export` must not be found inside a longer unrelated token.
  assert.equal(matchHelpTopic("reexported", "en"), null);
  assert.equal(matchHelpTopic("exporting", "en"), "export");
});

test("normalisation folds case, accents, harakat and alef variants, and strips punctuation", () => {
  assert.equal(normalizeForMatch("  Éditeur, VERSION!  "), "editeur version");
  assert.equal(normalizeForMatch("أإآ"), normalizeForMatch("ااا"));
  assert.equal(normalizeForMatch("مُرَاجَعَة"), normalizeForMatch("مراجعه"));
});

// ------------------------------------------------------------ route context

const NONE = { documentId: null, runId: null, documentRunParam: null };

test("only a document page names a document, only review and run pages name a run", () => {
  assert.deepEqual(routeContext(`/workspace/${DOC_ID}`), { ...NONE, documentId: DOC_ID });
  // A document page's `?run=` is a candidate only, never the run itself.
  assert.deepEqual(routeContext(`/workspace/${DOC_ID}`, `?run=${RUN_ID}`), {
    documentId: DOC_ID,
    runId: null,
    documentRunParam: RUN_ID,
  });
  assert.deepEqual(routeContext(`/review/${RUN_ID}`), { ...NONE, runId: RUN_ID });
  assert.deepEqual(routeContext(`/runs/${RUN_ID}`), { ...NONE, runId: RUN_ID });
  // `?run=` means nothing on any other page.
  assert.deepEqual(routeContext(`/review/${RUN_ID}`, "?run=run-other"), { ...NONE, runId: RUN_ID });
  for (const path of ["/workspace", "/review", "/privacy", "/admin", "/editor/doc-1", null]) {
    assert.deepEqual(routeContext(path), NONE, String(path));
  }
});

test("a malformed id in the path or in ?run= is not taken", () => {
  assert.equal(routeContext("/workspace/a%20b").documentId, null);
  assert.equal(routeContext("/workspace/%E0%A4%A").documentId, null);
  assert.equal(routeContext(`/workspace/${DOC_ID}`, "?run=../secrets").documentRunParam, null);
  assert.equal(routeContext(`/review/${"a".repeat(65)}`).runId, null);
});

// ------------------------------------------------------------ the subject

test("a document question sends the user's own words and nothing else", () => {
  const body = questionJobBody("  What is the notice period?  ", DOC_ID, "k-1");
  assert.deepEqual(body, {
    kind: "agent",
    document_id: DOC_ID,
    subject: "What is the notice period?",
    idempotency_key: "k-1",
  });
  assert.deepEqual(Object.keys(body!).sort(), ["document_id", "idempotency_key", "kind", "subject"]);
});

test("an empty or over-long question is not sent", () => {
  assert.equal(questionJobBody("   ", DOC_ID, "k"), null);
  assert.equal(questionJobBody("x".repeat(MAX_SUBJECT + 1), DOC_ID, "k"), null);
  assert.equal(questionJobBody("x".repeat(MAX_SUBJECT), DOC_ID, "k")?.subject?.length, MAX_SUBJECT);
});

test("the subject builder has no parameter through which document text could arrive", () => {
  // Three parameters: the typed text, the document id, the key. A fourth would be a channel.
  assert.equal(questionJobBody.length, 3);
  // And the conversation hook builds the subject only through it.
  const hook = code("components/assistant/useAssistantConversation.ts");
  assert.equal(hook.includes("subject"), false, "the hook must not spell a subject itself");
  assert.ok(hook.includes("questionJobBody(question, documentId, jobKey(entryId))"));
});

test("start an analysis sends no subject at all", () => {
  assert.deepEqual(analysisJobBody(DOC_ID, "k-2"), {
    kind: "agent",
    document_id: DOC_ID,
    idempotency_key: "k-2",
  });
});

// ------------------------------------------------------------ the confirm gate

const navigate: GuidedAction = { kind: "navigate", place: "privacy" };
const exporting: GuidedAction = {
  kind: "export",
  runId: RUN_ID,
  format: "pdf",
  theme: "classique",
};

test("a proposed action is pending and nothing is handed out to execute", () => {
  const executed: GuidedAction[] = [];
  const entries = proposeAction([], "p1", navigate);
  assert.equal(entries.length, 1);
  const proposal = entries[0] as Extract<ChatEntry, { kind: "proposal" }>;
  assert.equal(proposal.status, "pending");
  // The proposal itself is inert: nothing runs until confirmProposal hands the action back.
  assert.deepEqual(executed, []);
});

test("confirm hands the action out exactly once", () => {
  const executed: GuidedAction[] = [];
  const run = (entries: readonly ChatEntry[], id: string) => {
    const gate = confirmProposal(entries, id);
    if (gate.action !== null) executed.push(gate.action);
    return gate.entries;
  };
  let entries = proposeAction([], "p1", navigate);
  entries = run(entries, "p1");
  entries = run(entries, "p1"); // a double click
  assert.deepEqual(executed, [navigate]);
  assert.equal((entries[0] as { status: string }).status, "running");
});

test("a cancelled, unknown, running or settled proposal can never be confirmed", () => {
  const cancelled = cancelProposal(proposeAction([], "p1", navigate), "p1");
  assert.equal(confirmProposal(cancelled, "p1").action, null);
  assert.equal(confirmProposal(proposeAction([], "p1", navigate), "nope").action, null);

  const running = confirmProposal(proposeAction([], "p1", navigate), "p1").entries;
  assert.equal(confirmProposal(running, "p1").action, null);
  assert.equal((cancelProposal(running, "p1")[0] as { status: string }).status, "running");

  const done = settleProposal(running, "p1", { ok: true, result: null });
  assert.equal(confirmProposal(done, "p1").action, null);
});

test("a failed proposal is retried only by another confirm click, with the same entry", () => {
  const running = confirmProposal(proposeAction([], "p1", navigate), "p1").entries;
  const failed = settleProposal(running, "p1", { ok: false, messageKey: "error.authorization_denied" });
  const proposal = failed[0] as Extract<ChatEntry, { kind: "proposal" }>;
  assert.equal(proposal.status, "failed");
  assert.equal(proposal.messageKey, "error.authorization_denied");
  assert.deepEqual(confirmProposal(failed, "p1").action, navigate);
});

test("export choices change only while the proposal is pending", () => {
  const pending = proposeAction([], "p1", exporting);
  const changed = updateExportChoice(pending, "p1", { format: "docx", theme: "original" });
  const action = (changed[0] as Extract<ChatEntry, { kind: "proposal" }>).action;
  assert.deepEqual(action, { ...exporting, format: "docx", theme: "original" });

  // Once confirmed, the request that runs is the one the user confirmed.
  const running = confirmProposal(pending, "p1").entries;
  assert.equal(
    ((updateExportChoice(running, "p1", { format: "csv" })[0] as Extract<ChatEntry, { kind: "proposal" }>)
      .action as { format: string }).format,
    "pdf",
  );
});

test("rendering a proposal makes no request; it shows a confirm button", async () => {
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { createElement } = await import("react");
  const { AssistantLog } = await import("../components/assistant/AssistantLog.tsx");
  const { translator } = await import("../lib/i18n/client.ts");

  const realFetch = globalThis.fetch;
  let requests = 0;
  globalThis.fetch = (() => {
    requests += 1;
    return Promise.reject(new Error("no request expected"));
  }) as typeof fetch;
  try {
    const html = renderToStaticMarkup(
      createElement(AssistantLog, {
        entries: proposeAction([], "p1", exporting),
        context: {
          t: translator("en"),
          locale: "en",
          currentDocumentId: null,
          canRun: false,
          askedIds: new Set<string>(),
          liveRunEntryId: null,
          topicAction: () => null,
        },
        handlers: {
          onConfirm: () => {},
          onCancel: () => {},
          onExportChoice: () => {},
          onAskDocument: () => {},
          onPropose: () => {},
        },
      }),
    );
    assert.equal(requests, 0);
    assert.ok(html.includes(">Confirm<"), "the confirm button is rendered");
    assert.ok(html.includes(">Cancel<"));
    // A pending PDF export offers the theme picker inside the proposal.
    assert.ok(html.includes("theme-picker"));
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("typed text is rendered as escaped text, and each voice is labelled", async () => {
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { createElement } = await import("react");
  const { AssistantLog } = await import("../components/assistant/AssistantLog.tsx");
  const { translator } = await import("../lib/i18n/client.ts");
  const t = translator("en");
  const entries: ChatEntry[] = [
    { id: "u1", kind: "user", text: "<img src=x onerror=alert(1)>" },
    { id: "g1", kind: "guide", topic: "review" },
    { id: "r1", kind: "run", runId: RUN_ID, documentId: DOC_ID },
  ];
  const html = renderToStaticMarkup(
    createElement(AssistantLog, {
      entries,
      context: {
        t,
        locale: "en",
        currentDocumentId: DOC_ID,
        canRun: true,
        askedIds: new Set<string>(),
        liveRunEntryId: null,
        topicAction: () => null,
      },
      handlers: {
        onConfirm: () => {},
        onCancel: () => {},
        onExportChoice: () => {},
        onAskDocument: () => {},
        onPropose: () => {},
      },
    }),
  );
  assert.equal(html.includes("<img"), false);
  assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"));
  assert.ok(html.includes(t("agentDot.label.guide")));
  assert.ok(html.includes(t("agentDot.label.ai")));
  assert.ok(html.includes(t("agentDot.topic.review.answer")));
});

// ------------------------------------------------------------ what it may call

test("the assistant calls only the job, job list and export routes", () => {
  const sources = [
    "components/assistant/AgentDot.tsx",
    "components/assistant/AssistantLog.tsx",
    "components/assistant/useAssistantConversation.ts",
    "components/assistant/guidedActions.ts",
    "components/assistant/helpTopics.ts",
  ].map(code);
  const targets = sources.flatMap((source) =>
    [...source.matchAll(/fetch\(\s*[`"']([^`"'?]*)/g)].map((match) => match[1]),
  );
  assert.deepEqual([...new Set(targets)].sort(), ["/api/exports", "/api/jobs"]);
  for (const source of sources) {
    // No review decision, no admin write, no provider change, and nothing persisted or logged.
    assert.equal(/\/api\/runs\/[^"'`]*review|\/api\/admin|\/review"\s*,\s*\{\s*method/.test(source), false);
    assert.equal(/localStorage|sessionStorage|document\.cookie|console\./.test(source), false);
  }
});

test("the action vocabulary has no approve, reject or admin write", () => {
  const source = code("components/assistant/guidedActions.ts");
  const kinds = [...source.matchAll(/readonly kind: "([a-zA-Z]+)"/g)].map((match) => match[1]);
  assert.deepEqual(
    [...new Set(kinds)].sort(),
    ["analyse", "error", "export", "guide", "navigate", "openReview", "proposal", "run", "unknown", "user"],
  );
  assert.deepEqual([...NAV_PLACES], ["workspace", "review", "privacy", "admin"]);
});

test("a refusal shows the BFF's catalogue key, and only a key", () => {
  assert.equal(refusalKey({ message_key: "error.authorization_denied" }), "error.authorization_denied");
  assert.equal(refusalKey({ message_key: "<b>raw upstream text</b>" }), "error.unexpected");
  assert.equal(refusalKey({ message: "Forbidden" }), "error.unexpected");
  assert.equal(refusalKey(null), "error.unexpected");
});

test("the newest agent run is taken from a job page, skipping other kinds and bad ids", () => {
  assert.equal(
    latestAgentRunId({
      items: [
        { kind: "export", run_id: "run-export" },
        { kind: "agent", run_id: "bad id" },
        { kind: "agent", run_id: RUN_ID },
        { kind: "agent", run_id: "run-older" },
      ],
    }),
    RUN_ID,
  );
  assert.equal(latestAgentRunId({ items: [] }), null);
  assert.equal(latestAgentRunId("nope"), null);
  assert.equal(idField({ run_id: RUN_ID }, "run_id"), RUN_ID);
  assert.equal(idField({ job_id: "../x" }, "job_id"), null);
});

// ------------------------------------------------------------ catalogues

test("every key the assistant and the theme picker use exists in fr, ar and en", () => {
  const used = new Set<string>();
  for (const file of [
    "components/assistant/AgentDot.tsx",
    "components/assistant/AssistantLog.tsx",
    "components/assistant/useAssistantConversation.ts",
    "components/review/ExportThemePicker.tsx",
    "components/review/ExportForm.tsx",
  ]) {
    for (const match of read(file).matchAll(/"((?:agentDot|review\.export|run|assistant)\.[A-Za-z.]+)"/g)) {
      if (!match[1]!.endsWith(".")) used.add(match[1]!);
    }
  }
  for (const topic of HELP_TOPICS) {
    for (const part of ["title", "answer", "keywords"]) used.add(`agentDot.topic.${topic}.${part}`);
  }
  for (const place of NAV_PLACES) used.add(`agentDot.action.navigate.${place}`);
  for (const kind of ["analyse", "openReview", "export", "navigate"]) {
    used.add(`agentDot.confirm.${kind}`);
  }
  for (const kind of ["analyse", "openReview", "export"]) used.add(`agentDot.action.${kind}`);
  for (const theme of EXPORT_THEME_VALUES) {
    used.add(`review.export.theme.${theme}`);
    used.add(`review.export.theme.${theme}.description`);
  }
  assert.ok(used.size > 60, `expected the whole key family, found ${used.size}`);

  for (const locale of ["fr", "ar", "en"]) {
    const messages = catalog(locale);
    for (const key of used) {
      assert.ok(key in messages, `${locale} is missing ${key}`);
      assert.ok(messages[key]!.trim().length > 0, `${locale}/${key} is empty`);
    }
  }
});

test("every topic has keywords in every locale", () => {
  for (const locale of ["fr", "ar", "en"]) {
    for (const topic of HELP_TOPICS) {
      const keywords = catalog(locale)[`agentDot.topic.${topic}.keywords`]!.split(",");
      assert.ok(keywords.length >= 5, `${locale}/${topic} has too few keywords`);
    }
  }
});

// ------------------------------------------------------------ review fix 1: no cross-document ask

const OTHER_DOC = "doc-0002";
const typedOn = (documentId: string | null): Extract<ChatEntry, { kind: "unknown" }> => ({
  id: "u-typed",
  kind: "unknown",
  question: "what is the notice period?",
  documentId,
});

test("an unanswered entry may be asked only on the document page it was typed on", () => {
  assert.equal(canAskFromEntry(typedOn(DOC_ID), DOC_ID, true), true);
  // Typed on A, now viewing B: the text was never a question about B.
  assert.equal(canAskFromEntry(typedOn(DOC_ID), OTHER_DOC, true), false);
  assert.equal(canAskFromEntry(typedOn(DOC_ID), null, true), false);
  // Typed off any document, now on one: still not a question about it.
  assert.equal(canAskFromEntry(typedOn(null), DOC_ID, true), false);
  assert.equal(canAskFromEntry(typedOn(DOC_ID), DOC_ID, false), false);
});

async function renderLog(entries: readonly ChatEntry[], currentDocumentId: string | null): Promise<string> {
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { createElement } = await import("react");
  const { AssistantLog } = await import("../components/assistant/AssistantLog.tsx");
  const { translator } = await import("../lib/i18n/client.ts");
  return renderToStaticMarkup(
    createElement(AssistantLog, {
      entries,
      context: {
        t: translator("en"),
        locale: "en",
        currentDocumentId,
        canRun: true,
        askedIds: new Set<string>(),
        liveRunEntryId: null,
        topicAction: () => null,
      },
      handlers: {
        onConfirm: () => {},
        onCancel: () => {},
        onExportChoice: () => {},
        onAskDocument: () => {},
        onPropose: () => {},
      },
    }),
  );
}

test("the ask button is rendered on the typing document and absent on another", async () => {
  const { translator } = await import("../lib/i18n/client.ts");
  const t = translator("en");
  const button = `>${t("agentDot.askDocument")}</button>`;

  const same = await renderLog([typedOn(DOC_ID)], DOC_ID);
  assert.ok(same.includes(button));

  const other = await renderLog([typedOn(DOC_ID)], OTHER_DOC);
  assert.equal(other.includes(button), false);
  assert.ok(other.includes(t("agentDot.askDocument.otherDocument")));

  const elsewhere = await renderLog([typedOn(null)], DOC_ID);
  assert.equal(elsewhere.includes(button), false);
});

test("the ask path sends the entry's own document, never the open page's", () => {
  const hook = code("components/assistant/useAssistantConversation.ts");
  assert.ok(hook.includes("canAskFromEntry(entry, currentDocumentId, canRun)"));
  assert.ok(hook.includes("askDocument(entry.id, entry.question, entry.documentId)"));
  assert.ok(hook.includes('kind: "unknown", question: text, documentId'));
  // The surface hands over only the entry id: no question and no document from the page.
  const dot = code("components/assistant/AgentDot.tsx");
  assert.ok(dot.includes("onAskDocument: (entryId) => chat.askFromEntry(entryId, documentId, can.run)"));
});

// ------------------------------------------------------------ review fix 2: the export run is named before the confirm

const jobPage = (...items: { kind: string; run_id: string }[]) => ({ items });
const NEWEST = `run-${"9".repeat(32)}`;
const SHOWN = `run-${"5".repeat(32)}`;

test("a document page's ?run= is used only when the document's own job list contains it", () => {
  const page = jobPage({ kind: "agent", run_id: NEWEST }, { kind: "agent", run_id: SHOWN });
  assert.equal(chooseExportRun(page, SHOWN), SHOWN);
  assert.equal(chooseExportRun(page, null), NEWEST);
  // A crafted link naming a run of another document, or a non-agent job, is not taken.
  assert.equal(chooseExportRun(page, RUN_ID), NEWEST);
  assert.equal(chooseExportRun(jobPage({ kind: "export", run_id: SHOWN }), SHOWN), null);
  assert.equal(chooseExportRun(jobPage(), null), null);
  assert.equal(chooseExportRun(null, SHOWN), null);
});

test("the export card names its run, and the confirm hands out exactly that run", async () => {
  const html = await renderLog(proposeAction([], "p1", exporting), null);
  assert.ok(html.includes(`title="${RUN_ID}"`));
  assert.ok(html.includes(shortRunId(RUN_ID)));
  const gate = confirmProposal(proposeAction([], "p1", exporting), "p1");
  assert.equal(gate.action?.kind === "export" ? gate.action.runId : null, RUN_ID);
  assert.equal(shortRunId(RUN_ID), `${RUN_ID.slice(0, 12)}\u2026`);
  assert.equal(shortRunId("run-1"), "run-1");
});

test("the run is resolved before the proposal exists, and never after the confirm", () => {
  const hook = code("components/assistant/useAssistantConversation.ts");
  const runExport = hook.slice(hook.indexOf("const runExport"), hook.indexOf("const perform"));
  assert.ok(runExport.length > 0);
  assert.equal(runExport.includes("documentJobs"), false, "no lookup after the confirm");
  assert.ok(runExport.includes("const runId = action.runId;"));

  const prepare = hook.slice(hook.indexOf("const prepareExport"), hook.indexOf("const askHelp"));
  assert.ok(prepare.indexOf("chooseExportRun") >= 0);
  assert.ok(prepare.indexOf("chooseExportRun") < prepare.indexOf("proposeAction"));
  assert.equal(prepare.includes("fetch(\"/api/exports\""), false, "preparing writes nothing");
});
