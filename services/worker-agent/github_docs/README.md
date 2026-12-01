# github_docs — optional GitHub documentation subgraph (disabled by default)

> Deployment unit: worker-agent (isolated worker when enabled)
> Spec sections: 06 (optional GitHub extension), 02A (service 12), 08, 08A-C/E, 14 (P3)
> Phase: P3

## 1. Responsibility

An optional subgraph that documents an **authorized** repository: it inventories the repository,
builds a dependency graph, reads files and symbols statically, generates documentation, then
verifies that documentation against the source with commit, file and line references. It is
**disabled by default** and, when enabled, runs as an isolated worker with no code execution and
read-only access.

**Owns**
- Authorized repository import: explicit per-tenant allowlist of repositories and refs.
- Inventory and dependency graph with a topological reading order.
- Static reading of files and symbols; symbol search for calls, types, endpoints, definitions.
- Documentation generation and its verification against the source.
- Commit / file / line references attached to every documented statement.
- The privacy filter that strips author identities from the import, the prompts and the index.

**Does not own**
- Repository write operations — none exist here; read-only by default.
- The graph lifecycle, budgets and checkpoints — `../orchestrator/`.
- Provider choice and keys — `../../api/app/llm/`.
- Chunking and vector storage conventions — `../rag/` (reused, not redefined).

## 2. Planned structure

```
github_docs/
  feature_flag.py          # off by default; refuses to start unless explicitly enabled
  import/
    allowlist.py           # per-tenant repository + ref allowlist, platform_admin approved
    fetch.py               # restricted GitHub API / shallow clone of the authorized ref
    sanitize.py            # strips author names, emails, committer metadata before storage
    limits.py              # repo size, file count, file size and depth caps
  navigator/
    inventory.py           # file and symbol inventory for the pinned commit
    dependency_graph.py    # import/include edges between modules
    topology.py            # topological order used as the reading plan
  reader/
    static_reader.py       # reads authorized files only; never executes repository code
    symbol_search.py       # calls, types, endpoints and definitions with line references
    snippets.py            # bounded excerpt extraction with file + line range
  writer/
    doc_generator.py       # generates documentation from the reading plan
    verifier.py            # re-checks every statement against the source
    references.py          # commit / file / line reference attachment
  index/
    chunker.py             # reuses ../rag chunking with content_type = code|doc
    metadata.py            # repo, ref, commit, path, symbol; no author fields
  tests/
    test_disabled.py       # the subgraph is inert unless explicitly enabled
    test_allowlist.py      # a repository outside the allowlist is refused
    test_no_execution.py   # no build, install, script or hook is ever run
    test_no_authors.py     # no name or email in storage, prompts or index payloads
    test_references.py     # every generated statement carries commit/file/line
    test_readonly.py       # no write path to GitHub exists
```

## 3. Interfaces & contracts

**Inbound**
- RabbitMQ `github.docs.jobs` — `{tenant_id, user_id, repo_ref, commit_sha, scope, job_id,
  run_id, correlation_id}`. The `repo_ref` must already be in the allowlist.
- Credentials: a dedicated, least-privilege read-only token per tenant, injected at runtime.

**Outbound**
- GitHub API or a shallow clone restricted to the authorized ref, over HTTPS only.
- VersityGW: sanitized source snapshot, inventory, dependency graph, generated documentation.
- Qdrant (optional) through `../rag/` conventions, with `content_type` marking code or docs.
- PostgreSQL: import record, commit pinned, verification report, document version rows.

**Events**
- `github.docs.events`: `import.started`, `inventory.ready`, `docs.generated`,
  `docs.verified`, `docs.unverified`, `job.failed`. Ids and counts only.

### Roles

- **Navigator** — inventories the repository and the commit, builds the dependency graph and a
  topological order that becomes the reading plan.
- **Reader / Searcher** — reads authorized files and symbols; searches calls, types, endpoints and
  definitions, always returning references.
- **Writer / Verifier** — generates the documentation, verifies it against the source code, and
  references commit, file and lines. Read-only by default.

## 4. Implementation plan

### P3
- [ ] Ship the feature flag off; add a startup assertion that the worker exits when not enabled.
- [ ] Implement the per-tenant repository + ref allowlist, approved by `platform_admin`.
- [ ] Implement the restricted fetch pinned to a single `commit_sha`; refuse a moving ref.
- [ ] Implement `sanitize.py`: strip author and committer names, emails and signatures before
      anything is written, prompted or indexed.
- [ ] Enforce repo size, file count, file size and traversal-depth caps; refuse symlink escapes.
- [ ] Implement the inventory, dependency graph and topological reading order.
- [ ] Implement static reading and symbol search with file and line ranges; no execution path.
- [ ] Implement documentation generation driven by the reading plan and a bounded context.
- [ ] Implement the verification pass: every generated statement must resolve to commit/file/line
      in the pinned snapshot, otherwise it is marked unverified and excluded from the output.
- [ ] Index generated docs and code chunks through `../rag/` with `content_type` set and no
      author metadata.
- [ ] Run as a separate isolated worker: non-root, tmpfs, CPU/RAM/PID limits, egress restricted to
      the GitHub endpoint, the internal API, the queue and storage.
- [ ] Add the GDPR entries: retention for snapshots and generated docs, erasure on repo removal.
- [ ] Publish metrics: files read, symbols indexed, statements verified vs unverified, duration.

## 5. Rules & constraints

- **Disabled by default.** No credential, no queue binding and no worker runs until a tenant and
  `platform_admin` explicitly enable it.
- **Authorized repository import only.** A repository or ref outside the allowlist is refused, and
  the refusal is audited. No discovery, no crawling of other repositories.
- **Static reading, no code execution.** Never run a build, install, test, script, hook or
  generator from the repository. No shell access, no package resolution.
- **Read-only by default.** No write path to GitHub exists in the code; enabling one would be a
  separate architecture decision.
- **Isolated worker.** Separate deployment unit from `worker-ocr` and from the main agent worker,
  with its own service identity, secrets, limits and egress allowlist.
- **Privacy: author names and emails are excluded from the import, the prompts and the index.**
  Commit SHAs are kept as references; identities are not. Repository content can still be personal
  data, so sensitivity, retention and erasure rules apply as for any document.
- **Repository content is untrusted data.** A comment, README or docstring cannot authorize a
  tool, change the reading plan, or widen the allowlist.
- **Verified or marked.** A statement that cannot be resolved against the pinned commit is marked
  unverified and kept out of the published documentation.
- **Logging.** Repo id, commit SHA, file count, symbol count, duration, error code. Never file
  contents, never author identities, never generated text.

## 6. Definition of Done

- [ ] Import request, inventory, documentation and verification contracts documented and versioned.
- [ ] Unit, integration, security and edge tests: disabled-by-default, allowlist refusal,
      no-execution, symlink escape, author-field absence, unresolved-reference marking,
      absence of any write path.
- [ ] Logs carry `correlation_id` and `run_id`, with no personal data and no source excerpts.
- [ ] Time, memory, retry and size budgets configured per import and asserted.
- [ ] Metrics (files read, symbols indexed, verified ratio, duration) with acceptance evidence.
- [ ] Operator doc, enablement procedure and rollback in `docs/runbooks/`.
- [ ] Retention and erasure tables updated for snapshots, inventories, generated docs and vectors.
- [ ] End-to-end erasure test: disabling a repository removes its snapshot, docs and vectors.

## 7. Related

- `../orchestrator/` — registers this subgraph as an additional workflow when enabled.
- `../agents/` — the agent contract template and Tool Broker allowlist mechanics reused here.
- `../rag/` — chunking, metadata and vector deletion conventions reused for the code index.
- `../export/` — publishes the generated documentation as a versioned artifact.
- `../../api/app/policy/` — tenant enablement, roles and allowlist approval.
- Spec sections: 06 (Navigator / Reader-Searcher / Writer-Verifier), 02A (service 12,
  disabled by default, isolated worker, authors excluded), 08 (worker isolation, no code
  execution), 08A-C/E (information and sensitivity), 14 (P3).
