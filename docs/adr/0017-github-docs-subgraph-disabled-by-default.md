# 0017 - The GitHub documentation subgraph is disabled by default, read-only and isolated
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, security reviewer, privacy officer, infra-ops
Spec sections: 01, 02A, 06, 08, 08A-C, 14
Phase: P3

## Context

Section 02A describes service 12, *GitHub Documentation*, as an option and sets its terms in one
line: *"GitHub API/clone restreint ; worker isolé sans exécution de code ; références
commit/fichier/ligne ; noms et emails d'auteurs exclus de l'import, des prompts et de l'index"*, with
the deployment note *"Désactivé par défaut ; worker isolé à l'activation."* Section 06 gives it four
agents — Navigator, Reader/Searcher, Writer/Verifier — and states *"Lecture seule par défaut"*.
Section 14 places it in P3.

Three distinct risks explain why this option carries more conditions than any other.

**Code execution.** A repository is a pile of executable material: build scripts, hooks, setup files,
submodule definitions. A worker that clones a repository and then builds or runs anything from it has
executed untrusted code inside the perimeter. Section 08 already forbids free shell access and
repository code execution; this service is where that rule would be tested hardest, so it is restated
as a property of the service rather than left to a general principle.

**Prompt injection with a wider blast radius.** Repository content is untrusted data exactly like a
document, but it is content an attacker can *author* — a README or a code comment that contains
instructions, submitted as a pull request to a public repository DocAgent is asked to document. The
section 08 rule that a document cannot authorise a tool, and the Tool Broker as the single gate with
a strict schema and allowlist, are what keep that inert; see
[`../../services/worker-agent/tests/test_prompt_injection_inertness.py`](../../services/worker-agent/tests/test_prompt_injection_inertness.py)
for how the property is asserted in the pipeline generally.

**Personal data nobody asked to process.** This is the condition most easily overlooked. Git history
is full of author names and email addresses — in commits, blame, and co-author trailers. Importing a
repository therefore ingests the personal data of contributors who are not tenant users, were never
informed, and have no relationship with the operator. Section 02A's answer is categorical and
structural: author names and emails are excluded from the import, from the prompts and from the
index. Not redacted at display time; excluded at ingestion. The spec index maps the Article 14
information duty (08A-C, *"Information des personnes"*) to this service for that reason.

What is *implemented* is the boundary, not the service:
[`../../services/worker-agent/github_docs/README.md`](../../services/worker-agent/github_docs/README.md)
is the module's specification and contains no code, and activation is a separate compose overlay,
[`../../infra/compose/compose.github-docs.yaml`](../../infra/compose/compose.github-docs.yaml), so it
is absent from the base stack rather than merely switched off inside it.

## Decision

The GitHub documentation subgraph ships disabled, absent from the base deployment; when activated it
runs as an isolated, read-only worker that executes no repository code, cites commit, file and line,
and excludes author names and email addresses from the import, from every prompt and from the index.

## Options rejected

- **Enabled by default** — would ship a feature that reaches an external network and ingests third
  parties' personal data to every operator, including those who never wanted it. Disabled by default
  means the risk arrives only with an explicit decision, which is also what makes that decision
  recordable.
- **Running it in the existing `worker-agent` unit** — would give repository content the same process
  as document processing and the same network reach. Section 02A requires an isolated worker at
  activation, and section 08 requires workers to be non-root with a temporary filesystem, CPU/RAM/PID
  limits, no Docker socket, no sensitive host mount, closed egress except explicit destinations, and
  distinct service identities and secrets. This is the "independent security need" test from
  [`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md) passing cleanly.
- **Write access to repositories** — section 06 says read-only by default. Write access would let a
  prompt-injected instruction in a repository produce a commit, turning a documentation tool into a
  supply-chain write primitive.
- **Executing builds or tooling to get richer analysis** — the most tempting option, since running a
  type checker or build would produce better documentation than static reading. It is also precisely
  the thing section 08 forbids. Static reading and symbol search only.
- **Importing author names and emails "for attribution"** — a plausible product rationale and the one
  section 02A refuses. Attribution to a commit SHA is available without attributing to a person, and
  it is the SHA that makes a documentation claim verifiable anyway.
- **Redacting authors at display time instead of at import** — leaves the personal data in the index
  and in prompts, which is where section 02A forbids it. A display filter is one bug away from being
  bypassed, and it does not help the data that was already sent to a provider in a prompt.

## Consequences

**Easier.** The base deployment has no outbound reach to a code host and no third-party personal data
at all. Activation is a reversible overlay with a procedure, so enabling and disabling are operations
rather than migrations.

**Harder.** Documentation quality is bounded by what static reading can establish: a dependency graph
and symbol references, not behaviour. The author-exclusion rule also means the import pipeline has to
strip fields from Git metadata reliably — and Git puts identities in more places than first expected
(commit author and committer, tags, co-author trailers, mailmap, and inside file content such as
changelogs and licence headers). The last of those is the hard case, because it is content rather than
metadata.

**Must now be watched.**
- The egress allowlist for this worker, limited to the code host:
  [`../../infra/docker/egress-allowlist.md`](../../infra/docker/egress-allowlist.md).
- Worker isolation assertions: [`../../infra/docker/hardening.md`](../../infra/docker/hardening.md),
  [`../../scripts/ci-verify-hardening.sh`](../../scripts/ci-verify-hardening.sh).
- That no author name or email reaches the index, a prompt, or a log. This needs a positive test with
  a synthetic identity, in the spirit of
  [`../../scripts/log-leak-test.sh`](../../scripts/log-leak-test.sh).
- That repository content never influences a tool call — the Tool Broker allowlist holds.
- That documentation output cites commit, file and line, so a claim can be checked against the source.

## Compliance impact

Activation is a **new processing operation on a new category of data subjects**: repository
contributors, who are not tenant users. Under the ADR rules in [`README.md`](README.md), enabling an
optional component requires its own ADR, and that record must carry:

- The **legal basis and purpose** for processing repository content, per section 08A-B. Without them,
  the corpus stays blocked.
- The **Article 14 information** position for contributors, or a documented exception — section
  08A-C requires the tenant to inform people cited in documents or to document why it need not, and
  that duty does not evaporate because the data arrived through a Git clone.
- The **retention and erasure rows** for anything the import stores. A repository index is a store,
  and under [`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md)
  it must appear in the retention and erasure tables before it holds real data, and be covered by the
  end-to-end erasure proof.
- A **DPIA screening update**, and the sub-processor position for the code host, which is a recipient
  of the operator's or tenant's requests.
- The provider position for any model used on repository content, under
  [`0007-three-llm-provider-modes.md`](0007-three-llm-provider-modes.md).

The author-exclusion rule is the data-minimisation control that keeps this proportionate: the purpose
is documenting code, and a contributor's name and email are not necessary for that purpose.

## Verification

- [`../../services/worker-agent/github_docs/README.md`](../../services/worker-agent/github_docs/README.md)
  — the module contract, including the exclusions.
- [`../../infra/compose/compose.github-docs.yaml`](../../infra/compose/compose.github-docs.yaml) —
  activation as a separate overlay, absent from the base stack.
- [`../../infra/docker/hardening.md`](../../infra/docker/hardening.md) and
  [`../../scripts/ci-verify-hardening.sh`](../../scripts/ci-verify-hardening.sh) — non-root,
  temporary filesystem, resource limits, no Docker socket, closed egress.
- [`../../services/worker-agent/tests/test_prompt_injection_inertness.py`](../../services/worker-agent/tests/test_prompt_injection_inertness.py)
  — instruction-shaped untrusted content changes nothing in the execution path.
- [`../../scripts/log-leak-test.sh`](../../scripts/log-leak-test.sh) — the pattern for proving a
  synthetic identity does not appear where it must not.

## Related

- [`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md) — when a service
  earns its own unit
- [`0012-deterministic-decision-maker.md`](0012-deterministic-decision-maker.md) — untrusted content
  cannot select a tool
- [`0005-qdrant-optional.md`](0005-qdrant-optional.md) — the other optional component with an
  activation ADR
- [`../compliance/README.md`](../compliance/README.md) — legal basis and information duties
  (spec 08A-B, 08A-C)
