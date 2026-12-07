# AGENTS.md

Operational quick-start for AI agents in this repo. Full project rules: [`.claude/CLAUDE.md`](.claude/CLAUDE.md). Decisions: `docs/adr/` (21 ADRs — e.g. 0021: Tesseract CLI replaced OCRia-nano-1; 0006: Redis is cache-only).

DocAgent: document-intelligence platform (upload → OCR → Document IR → agents → RAG evidence → human review → versioned export) sized for one VPS: 8 GB RAM / 4 vCPU / 0 GPU. Python 3.12 + FastAPI services, Next.js 15.5 web, Bun workspaces, PostgreSQL 17 (RLS per tenant), RabbitMQ, Redis (cache-only), VersityGW (S3→POSIX), Tinyauth behind Caddy/Nginx.

## Orientation

- `docagent.html` (repo root, French) is the **specification**, not proof anything is built. Distinguish *specified* from *deployed*; the code is the truth. The README's "État du projet" table is verified against code.
- **Current state, by design — do not "fix":** no LLM client is wired, so `worker-agent` refuses to start (exit code 78) and there is no vector-index adapter (Qdrant must never be activated in the deploy). Generative parts are stubs behind ports.
- Before touching a directory, read its `README.md` — every folder has one with seven fixed sections. Update it **in the same change** as the code it describes.

## Commands

```bash
# 0. One-time setup: project .venv with locked deps; creates gitignored infra/env/*.env
#    from *.example templates (names only — you fill in dev values; never overwrites)
bash scripts/bootstrap-local.sh

# 1. Dev stack (workstation only — the full infra/compose stack does NOT build locally yet):
#    5 containers (pg, redis, mq, tinyauth, edge) on loopback ports 55432/56379/55672/8080,
#    then applies migrations
bun run stack:up      # down: bun run stack:down

# 2. API (second terminal)
set -a && . infra/env/api.env && set +a && PYTHONPATH=services/api:services/shared \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --app-dir services/api --reload

# 3. Web (third terminal; sources infra/env/web.env itself, runs on :3200)
bun run dev
```

Open **http://localhost:8080** — never `:3200` and never `127.0.0.1`: the Tinyauth session cookie is host-scoped, so the same app reached via `127.0.0.1` silently drops the session. Dev credentials: `grep DEV_LOGIN infra/env/edge-auth.env`.

### Verification gates (the same ones CI runs)

```bash
bash scripts/lint.sh                        # ruff + JS lint; check mode, never rewrites files
bash scripts/typecheck.sh                   # mypy per package; tsc for TS
bash scripts/test-unit.sh                   # pytest per package + coverage floor
bun run test                                # web unit tests (bun test)
bash scripts/contracts-generate.sh --check  # contract drift; writes nothing
bash scripts/migrate-check.sh --offline     # migration chain + privacy declarations; no DB needed
```

- Use these scripts, not `bun run lint` / `bun run typecheck` — the workspace-filter versions skip the Python packages.
- Single package: add `--package services/api` (accepted by test-unit, lint, typecheck). Single test: run pytest from inside the package, e.g. `cd packages/db && ../../.venv/bin/pytest tests/test_foo.py -k name`.
- E2E (Playwright): `bun run test:e2e` — needs the dev stack up plus `DOCAGENT_DEV_USER`/`DOCAGENT_DEV_PASSWORD` exported from `infra/env/edge-auth.env`.
- Contracts: `scripts/contracts-generate.sh` (no flag) **writes** `packages/contracts/generated/`; `--check` is the read-only drift gate. Generated code is committed — never hand-edit it. A schema change = version bump + review note in `docs/contracts/review-notes/`.

## Traps

- **Never run `pytest` or `mypy` from the repo root.** `services/shared` and `services/worker-agent` each ship a `tests/conftest.py` that shadow each other on `sys.path`, and mypy reads its config from the cwd (silently dropping `strict`). All gate scripts iterate per package for this reason — reproduce a finding the way they run it.
- **Root `db/` is a stale duplicate** (its migration chain ends at 0011). The live chain is `packages/db/migrations` (0001 → 0018). Never edit root `db/` — but note both are still picked up by the scripts' package discovery.
- **Script exit codes are load-bearing:** `0` pass, `1` gate violated, `2` missing prerequisite, `3` environment unavailable. No script exits 0 because it could not run — if a gate can't run, fix the environment instead of skipping it.
- **The coverage floor is declared, not invented:** `unit-coverage-min:` in `evaluation/baselines/unit-coverage.md`, read by `test-unit.sh` automatically. Never lower it to make a run pass.
- The API reads `API_ENV` — not `APP_ENV` (despite what `compose.prod.yaml` sets).
- Destructive scripts require `--yes` **and** an explicit `--target`, refuse anything that looks like production, and default to dry-run.

## Invariants (each has a gate; a violation fails CI)

- **No personal data in logs, not disableable in production:** no document content or excerpts, prompts, LLM responses, user questions, filenames, emails, keys, or cookies. `scripts/log-leak-test.sh` plants canaries and checks every sink.
- **Tenant scope on every repository call**, checked before read/retrieval/export/approval and re-checked on the result. `scripts/ci-verify-tenant-scoping.sh` statically rejects unscoped calls.
- **Fail closed:** no antivirus → quarantine; unknown sensitivity → Sensitive; no legal basis → corpus blocked.
- **Any new store or column holding personal data** must be added to the retention and erasure tables in the same change, with an end-to-end erasure test.
- PostgreSQL is the single source of truth. Redis is cache-only (TTL always set; key carries `tenant_id` + `user_id` + ACL version + corpus). RabbitMQ carries references, never content.
- Provider API keys are server-side only; no silent fallback to another provider, region, or retention policy.

## Conventions

- Documentation is **English**; domain proper nouns stay as-is (Document IR, Evidence Pack, Decision Maker, quarantine).
- Contracts first: `packages/contracts/` is the single source of truth for every wire shape. Never hand-write a type that exists there — that is how tenant filters and provenance fields quietly disappear.
- Phases P0 (foundations + privacy) → P1 (LLM/agents) → P2 (RAG) → P3 (advanced). Do not start P2 work before P0 is measurably done.
- Git: leave changes in the working tree. Never commit, push, tag, or create branches/PRs — print the suggested commit message and stop.
