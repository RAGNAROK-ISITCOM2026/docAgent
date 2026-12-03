# worker-agent/tests — Cross-module integration suite and the three release gates

> Deployment unit: n-a (test code; never shipped in the worker image)
> Spec sections: 04, 05, 06, 13, 14
> Phase: P2 library-only. See the phase note in the shared contract §8.

## 1. Responsibility

Everything that only breaks when the modules are wired together, plus the three suites the
project rules make gates rather than extras.

**Owns**
- `../conftest.py` — the single shared implementation of the fake ports and builders, used by
  this suite **and** by every per-module `*/tests/` directory.
- The integration suite over `analyse_subject → retrieve → profile_evidence → select_structure →
  render_report`, with fakes for every port: no network, no wall clock, no sleep, no provider.
- The three gates: **inter-tenant isolation**, **log leak**, **prompt-injection inertness**.
- `pipeline.py` — the only file that knows the five modules' call signatures.

**Does not own**
- Unit tests of a single module: those live in `rag/tests/`, `agents/structurer/tests/`,
  `export/tests/`, `orchestrator/tests/` and `services/shared/tests/`, each owned by its module.
- Structure-selection *quality scores* — `evaluation/harness/structure_selection/`.
- End-to-end erasure. Not implemented here and not implemented anywhere: there is no active
  store to erase from yet. That gate is open, not passing.

## 2. Structure

```
services/worker-agent/
  conftest.py                           # fake ports + builders, shared with every module's tests
  tests/
    README.md                           # this file
    pipeline.py                         # run_pipeline(): the only place signatures are wired
    corpus.py                           # deterministic Chunk / ScoredChunk corpora
    probes.py                           # synthetic PII probes, injection payloads, subjects
    test_pipeline_end_to_end.py         # fr / ar / en, intent match, ordering, determinism
    test_pipeline_degradation.py        # COMPARISON/TIMELINE degradation, gate, zero evidence
    test_template_contract.py           # i18n query keys never reach the index; registry gaps
    test_fake_port_conformance.py       # the fakes satisfy the runtime_checkable protocols
    test_inter_tenant_isolation.py      # gate 1
    test_log_leak.py                    # gate 2
    test_prompt_injection_inertness.py  # gate 3
```

## 3. Interfaces & contracts

### Fixtures exposed to every worker (from `../conftest.py`)

| Fixture | Yields | Notes |
| --- | --- | --- |
| `fake_embedder` | `FakeEmbeddingPort` | blake2b-derived vectors, stable across processes; `.describe()` → `EmbeddingDescriptor`; `.calls`, `.embedded_texts()` |
| `fake_store` | `FakeVectorStorePort` | empty in-memory store |
| `make_store` | the class | `make_store(chunks, leak_tenant=False)`; honours the `tenant_id` and `sensitivity_in` filters, records `.calls` / `.last_filters` |
| `fake_logger` | `FakeLoggerPort` | `.records`, `.events()`, `.strings()`, `.leaks(needle)` |
| `fixed_clock` | `FixedClock` | constant instant; `.advance(seconds=...)`, never sleeps |
| `ctx` | `RequestContext` | tenant `tenant-a`, role `READER`, `acl-v1`, `corpus-main` |
| `make_context` | `build_context(**overrides)` | keyword overrides on any field |
| `make_chunk` | `build_chunk(**overrides)` | accepts provenance shorthands: `document_id`, `page`, `block_id`, … |
| `make_scored_chunk` | `build_scored_chunk(**overrides)` | |
| `make_subject` | `build_subject(**overrides)` | |
| `make_evidence_pack` | `build_evidence_pack(**overrides)` | |
| `make_evidence_profile` | `build_evidence_profile(**overrides)` | |
| `make_provenance` | `build_provenance(**overrides)` | |

`FakeLoggerPort.leaks(needle)` walks every record to any depth — level, event, field keys, field
values, nested mappings, sequences and Pydantic models — and returns the offending records. That
is what makes the log-leak gate a real check rather than a message-substring check.

`FakeEmbeddingPort.describe()` exists because `EmbeddingPort` is `runtime_checkable`: without it
`isinstance(fake, EmbeddingPort)` is False. `test_fake_port_conformance.py` pins that for all four
ports, so a protocol change fails here once instead of silently in nine workers' suites.

### Running

Use the project-local `.venv` (CPython 3.12.15, the version the contract targets); the system
interpreter is 3.14 with neither pytest nor pydantic.

```
.venv/bin/python -m pytest services/worker-agent -q
```

**One package per invocation.** `services/shared` and `services/worker-agent` each ship a
`tests/conftest.py`; a single root-level run puts both directories on `sys.path`, one shadows the
other, and the losing package's `from conftest import ...` fails to collect. CI loops per package
for this reason.

The modules are not installed as packages yet, so `../conftest.py` puts `services/worker-agent`
and `services/shared` on `sys.path`. Remove that bridge once both `pyproject.toml` files are
installed.

## 4. Implementation plan

- [x] Shared fake ports and builders in one place.
- [x] End-to-end fr / ar / en; intent match; section order; SOURCES last and required.
- [x] `COMPARISON → FINDINGS` on one document; `TIMELINE → CONTEXT` on two dated chunks.
- [x] Confidence gate → baseline template; zero evidence → required sections `UNSUPPORTED`.
- [x] Byte-identical repeat runs, including `structure_id`.
- [x] Gate 1 inter-tenant, gate 2 log leak, gate 3 injection inertness.
- [x] No `structurer.query.*` i18n key ever reaches the store or the embedder.
- [x] The registry's deliberate gaps asserted as intent, not treated as defects.
- [x] The shared fakes conform to the `runtime_checkable` port protocols.
- [ ] End-to-end erasure gate — blocked: no active store exists (P0 work).
- [ ] Budget and timing assertions once a capacity target exists for this path.
- [ ] Wire the three gates into CI as a non-skippable job (`evaluation/harness/gates/`).
      **Partly true already, by inheritance:** `.github/workflows/ci.yml` job `python-tests`
      ("gate: python lint + typecheck + pytest") runs `pytest` once per Python package, which
      includes `services/worker-agent` and therefore all three gate files, and it fails the build
      on `no tests ran` / `collected 0 items` — so the gates cannot pass vacuously. Still missing:
      the job is conditional on the `source-presence` detector rather than unconditional, the
      three gates are not a separately named required check, and `evaluation/harness/gates/` does
      not exist (`evaluation/harness/README.md:59` marks it "NOT BUILT"). No test asserts the CI
      wiring itself.

## 5. Rules & constraints

- **An honest red beats a green that was arranged.** No test is skipped, xfailed or softened to
  make the suite pass. A missing module is a collection error, which is the correct signal.
- **Only the pipeline shape is adapted, never an assertion.** `pipeline.py` holds the five call
  signatures; a worker changing one fixes that file, not the tests.
- **Zero evidence is a state, not an exception.** `build_evidence_pack` fails closed by default
  and the report path opts in with `allow_empty=True`, so a required section renders
  `UNSUPPORTED` — which is itself the finding — instead of the run aborting.
  `test_packing_zero_evidence_fails_closed` pins the fail-closed default so both halves stay
  honest.
- **Probes are synthetic.** Every name, email, IBAN shape and Arabic name in `probes.py` was
  invented for testing, on a reserved `.test` domain and with an invalid IBAN checksum. No tenant
  document, no real person.
- **Injection tests hold `token_count` fixed** when they change chunk text. That is the
  experimental control: it isolates passage *content* from the structural statistics the outline
  is legitimately allowed to depend on.
- Tests are named for the behaviour they pin, one behaviour per test, so a failure names its own
  defect.

## 6. Definition of Done

- [x] Integration contract documented here and in `pipeline.py`.
- [x] Integration, security and edge-case tests present; unit tests belong to the modules.
- [x] Log-leak gate asserts every recorded field, and asserts the pipeline logged at all so the
      check cannot pass vacuously.
- [x] Inter-tenant gate covers retrieval, filters, pack construction, rendering and the ACL
      pre-check.
- [x] Deterministic: no network, no wall clock, no `PYTHONHASHSEED` dependence.
- [x] Acceptance evidence recorded: **186 tests, 186 passed, 0 failed, 0 skipped, 0.39 s**
      (`.venv`: CPython 3.12.15, pytest 9.2.0, pydantic 2.14.4; 2026-12-02; working tree on
      `926cca4`). Whole package including every module's unit tests: 1064 passed.
- [ ] End-to-end erasure gate — **open**, no store to erase from.
- [ ] Retention and erasure tables — nothing here creates a store, so no entry is owed yet.

## 7. Related

- `../README.md` — the worker and its deployment unit
- `../../shared/docagent_shared/` — the types and ports these fakes implement
- `evaluation/harness/structure_selection/` — structure-selection quality scores
- `evaluation/harness/README.md` — the three mandatory non-functional suites in CI
- `.claude/CLAUDE.md` §2, §3, §8 — the rules these gates enforce
