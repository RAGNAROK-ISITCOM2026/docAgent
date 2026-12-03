# Glossary

Documentation language is English. The proper nouns below are **kept as they are** — they are the
vocabulary of [`../docagent.html`](../docagent.html) (French) and of this repository, and renaming
them in translation would break the link back to the source. Each entry gives the English gloss and
the term's status.

A new term needs an entry here in the same change that introduces it.

Status column: **source** = the term appears in `docagent.html`; **repo** = introduced by this
repository to name something the source describes without naming.

---

## Domain objects

| Term | Status | Gloss |
|---|---|---|
| **Document IR** | source | The intermediate representation produced by extraction: sections, pages, blocks, tables, headings, language and coordinates, each block carrying a stable `block_id`. Everything downstream cites it rather than the original bytes. The source pairs it with the Chunker — *"Document IR / Chunker · sections · pages · tables · metadata"*. |
| **Evidence Pack** | source | The size-bounded set of retrieved passages handed to an agent, each with its score and its page/block reference, so a claim can be cited. The source requires it *"normalisé avec citation à la page et au bloc"* — normalised, with page- and block-level citation. |
| **Evidence Profile** | repo | Statistics only (counts, score distribution) computed over an Evidence Pack; the input to structure selection. Carries no passage text. |
| **Provenance** | source | The tuple that makes a citation resolvable: version, content hash, page, block. A citation that cannot resolve to all four is a hard error, not a warning. |
| **quarantine** (*quarantaine*) | source | The state every upload enters and cannot leave without a clean antivirus verdict **and** a recorded legal basis and purpose. Fails closed: *"le corpus reste bloqué en quarantaine (échec fermé)"*. |
| **needs_review** | source | A per-page state set when OCR confidence is too low to render the page as certain. It is surfaced, never silently smoothed over. |
| **Claim · Finding · Patch · Plan** | source | Agent outputs: an assertion to be supported, a problem detected, a proposed edit, and the selected workflow. |

## Orchestration

| Term | Status | Gloss |
|---|---|---|
| **LangGraph Supervisor** | source | The orchestration graph that holds run state, checkpoints, and fan-out/fan-in across agents. |
| **Decision Maker** | source | The deterministic router that selects a workflow — *"Decision Maker rules → plan, LLM si ambigu"*: rules first, an LLM consulted only when the rules are ambiguous. It never grants a permission, never picks a tool outside the allowlist, and never removes a human review that policy imposes. |
| **Tool Broker** | source | The single gate every tool call passes: *"Outils via Tool Broker, schéma strict, allowlist, timeout et audit"* — strict schema, allowlist, timeout, audit trail. Retrieved document content can never authorise a tool through it. |
| **Human Reviewer** / **Human Review** | source | The human decision step: approve, reject, annotate. Required where policy imposes it, and re-authorised at the moment of approval rather than at suggestion time. |
| **break-glass** | repo | The only path by which a `platform_admin` reads tenant content: a tenant-authorised, time-boxed, auto-expiring grant scoped to named documents, every use written to the authorization audit. The source states the zero-access rule; this repository names the exception. |

## Agents

The source's roster is *"Analyzer, Evidence/Retrieval, Editor, Auditor, Verifier, Structurer,
Evaluator et Human Reviewer"*, with an Export Planner named under the Agent Runtime Service.

| Term | Status | Gloss |
|---|---|---|
| **Analyzer** | source | Structure, facts, synthesis. |
| **Evidence/Retrieval** · **Retriever** | source | Fetches evidence: dense or hybrid search, filtered, optional rerank. The source uses both names; this repository standardises on **Retriever** for the agent and **Evidence/Retrieval** for the logical service. |
| **Auditor** | source | Contradictions and missing data. |
| **Editor** | source | Proposes patches. |
| **Verifier** | source | Checks a patch preserves meaning — *"patches · meaning preservation"*. |
| **Structurer** | source | Chooses the report structure; paired with the Exporter for JSON · CSV · PDF · DOCX. |
| **Evaluator** | source | Quality gates: rules, RAGAS, optional NLI. |
| **Navigator · Reader · Writer · Verifier** | source | The agents of the optional GitHub documentation subgraph, disabled by default (P3). |

## Platform and UI

| Term | Status | Gloss |
|---|---|---|
| **Privacy Center** | source | The tenant-facing surface for data subjects and tenant admins: notice, my data, export, rectification, deletion, rights requests, retention periods, and which AI provider is currently active. |
| **AG-UI** | source | The event protocol streamed to the browser over WebSocket for run progress. Events carry identifiers, statuses, counts and timings — never document text, prompt or model response. |
| **BFF** | source | Backend-for-frontend: the Next.js server-side layer that talks to the API. It never runs OCR, RAG batch work, or long generations. |
| **mode A / B / C** | source | The three provider modes: **A** a local endpoint on a client machine; **B** the tenant's own provider and key; **C** the platform key — disabled by default, requiring a DPA, tenant authorisation and transfer guarantees before activation. |

## Named third-party components

Kept verbatim; these are product names, and two of them are deliberate substitutions the source
calls out (*"No Kev · No Laya"* — not Keycloak, not MinIO/AIStor).

| Term | Gloss |
|---|---|
| **OCRia-nano-1** | The OCR model, run on CPU. |
| **LiteParse** | The parser that drives OCRia-nano-1. |
| **Tinyauth** | Identity, behind a reverse proxy doing forward-auth. Chosen instead of Keycloak in this variant. |
| **VersityGW** | S3-compatible object storage over POSIX. Chosen instead of MinIO/AIStor. |
| **Qdrant** | The vector index. **Optional**, and never the source of truth for ACL or versions. |
| **LangGraph** | The agent orchestration library. |
| **RAGAS** | The RAG evaluation harness; paired with a Faithfulness metric. |
| **NLI** | Natural-language inference, used for entailment checking. Optional, and only after a multilingual benchmark and a memory profile — *"NLI recommandé, pas obligatoire au MVP"*. |
| **Alloy** | The OpenTelemetry collector shipping to Loki / Prometheus / Grafana. |
| **LiteLLM** | Optional multi-provider gateway, considered only if provider governance demands it (P3). |

## Phases

| Term | Gloss |
|---|---|
| **P0** | Foundations **and privacy**. Privacy is P0, not a later phase. |
| **P1** | LLM and agents. |
| **P2** | RAG. Not started before P0 is *measurably* done. |
| **P3** | Advanced: NLI, the GitHub subgraph, externalised observability, load and restore drills. |

## Terms of art used precisely

| Term | Gloss |
|---|---|
| **specified** / **implemented** / **deployed** | The three states in [`status.md`](status.md). A README is a specification; it is never evidence that something runs. |
| **fail closed** | On doubt, refuse. Antivirus unavailable → quarantine. Unknown sensitivity → Sensitive. No legal basis and purpose → corpus blocked. No verified encryption at rest → no real documents. |
| **deployment unit** | A container actually deployed. The source names 14 *logical* services; launch runs 6–8 units. Boundaries are modules and permissions, not necessarily containers. |
| **ACL before and after** | The tenant filter and ACL are checked before read, retrieval, export and approval, **and re-checked** on the assembled result. |
| **untrusted data** | What retrieved document content and RAG passages are. A document cannot issue an instruction or authorise a tool. |

## Related

- [`README.md`](README.md) — the documentation map and its rules
- [`spec-index.md`](spec-index.md) — section `00..14` → the folders that expand each
- [`../docagent.html`](../docagent.html) — the source, read-only
