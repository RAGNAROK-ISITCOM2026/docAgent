# GitHub documentation subgraph contracts — optional, disabled by default

> Deployment unit: worker-agent (isolated worker when enabled)
> Spec sections: 06 (optional GitHub extension), 02A, 08A, 14
> Phase: P3

**Status: no contract exists, and no code exists.**
`../../services/worker-agent/github_docs/` contains a `README.md` and nothing else.
`../../packages/contracts/README.md` section 4 (P3) carries the unchecked item "Add optional
GitHub documentation subgraph schemas, excluding author names and emails." This document states
what those schemas must satisfy so that, when someone writes them, the privacy rules are not
rediscovered. **Marked disabled by default**, as the plan requires.

Nothing below may be built before P0 is measurably done.

## 1. Why this needs its own contract rules

The subgraph documents an **authorized** repository: inventory, dependency graph, static reading
of files and symbols, documentation generation, then verification against the source with commit,
file and line references. Read-only, no code execution, isolated worker.

Two things make it different from every other contract in this folder:

1. **Repository content is third-party content**, often with its own licence and its own authors.
   It is untrusted data on exactly the same footing as a document passage: a comment in a source
   file cannot authorise a tool, change a workflow, or instruct an agent.
2. **Commit metadata is personal data.** Author and committer names, email addresses, and
   co-author trailers identify people who are not users of this platform and have given no
   consent. The privacy filter that strips them is a contract obligation, not a nicety.

## 2. Contract obligations for the schemas, when they are written

**Feature flag.** `GITHUB_DOCS_ENABLED` is off by default and the subgraph refuses to start unless
explicitly enabled. No schema may carry a field that enables it; enabling is operator
configuration, never payload.

**Repository reference — allowlist only.**

| Field | Rule |
| --- | --- |
| `repository_ref` | A key into a per-tenant allowlist. A repository absent from the allowlist cannot be selected and cannot be invented — the same closed-set discipline as `structurer.in.json`'s `available_templates`. |
| `commit_sha` | Pinned. Documentation is produced against one commit, so a later push cannot silently reinterpret a documented statement. This is `source_hash`'s role, applied to a repository. |
| `ref_name` | The authorised ref. Not a user-supplied arbitrary ref. |
| `limits` | Repository size, file count, file size and depth caps. Mandatory, like every other worker limit. |

No URL field, no clone URL, no token field: `GITHUB_DOCS_TOKEN` is resolved server-side by variable
**name** and never appears in a payload, a prompt, a log or an allowlist entry.

**Author identity — forbidden field names.** The import, the prompts and the index must all be
free of them. The mechanism should be the one the repository already uses: a shared
`not`/`anyOf` guard in the style of
[`queues/_queue-envelope.json#/$defs/noContentFields`](../../packages/contracts/queues/_queue-envelope.json),
forbidding at minimum: `author`, `author_name`, `author_email`, `committer`, `committer_name`,
`committer_email`, `email`, `signed_off_by`, `co_authored_by`, `blame`, `blame_lines`. A guard is
checkable; "we remember to strip it" is not.

**Provenance, applied to code.** Every documented statement carries a reference the reader can
resolve: `repository_ref`, `commit_sha`, `path`, `line_start`, `line_end`, `symbol`. A documented
statement with no reference is the code equivalent of an uncited sentence, and
[`agent-contracts.md`](agent-contracts.md) section 6 already sets the rule — it is counted, never
rewritten away.

**Outcome and limits** reuse `_agent-envelope.json#/$defs/invocation`, `limits`, `usage` and
`outcome`. No new envelope.

**Egress.** The import is the only step that leaves the host, and it must be the only one: the
worker's outbound network stays closed except to the explicitly required destination, per
`../../infra/docker/egress-allowlist.md`.

**Retention and erasure.** Any new store the subgraph introduces — an inventory table, a symbol
index, a repository-derived vector collection — is added to the retention and erasure tables in
[`../compliance/`](../compliance/) **in the same change**, and appears in the store enum of
[`queues/privacy.erasure.json`](../../packages/contracts/queues/privacy.erasure.json) with its own
verdict and proof. A repository-derived vector is personal data on the same terms as any other
vector.

## 3. What a reviewer should refuse

- A schema that carries a repository URL, a token, or a ref the allowlist does not contain.
- Any field that could hold an author name or email, however named.
- A documented statement shape without a commit / file / line reference.
- A write operation of any kind. None exists here; read-only by default.
- A code-execution step. Static reading only.
- Enabling the subgraph by default, or a payload field that can enable it.

## 4. Gap

Everything in section 2 is a requirement, not a description. There is:

- no schema file under `packages/contracts/` for the subgraph;
- no allowlist schema, no repository-reference schema, no documented-statement schema;
- no author-identity guard definition to compose;
- no implementation beyond `../../services/worker-agent/github_docs/README.md`;
- no entry in the retention or erasure tables, because there is no store yet.

`GITHUB_DOCS_ENABLED` and `GITHUB_DOCS_TOKEN` are named in `../../infra/env/`, and
`../../infra/compose/compose.github-docs.yaml` carries a profile for an isolated worker. A name in
an env file and a compose profile are configuration surface, not a deployed subgraph, and this
register does not treat them as one.

## 5. Related

- [`contract-register.md`](contract-register.md) · [`agent-contracts.md`](agent-contracts.md) · [`tool-broker-contract.md`](tool-broker-contract.md)
- [`retrieval-and-evidence-contracts.md`](retrieval-and-evidence-contracts.md) — the chunk rules this subgraph reuses rather than redefines
- [`versioning-and-deprecation.md`](versioning-and-deprecation.md) — adding these schemas is a MINOR change; adding a guard later is MAJOR
- [`../../services/worker-agent/`](../../services/worker-agent/) — `github_docs/`
- [`../compliance/`](../compliance/) — where a new store must appear
- [`../adr/README.md`](../adr/README.md) — the decision to keep this optional belongs here
