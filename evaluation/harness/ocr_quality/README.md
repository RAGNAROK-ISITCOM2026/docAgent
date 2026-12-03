# harness/ocr_quality — How badly does OCR read a page, and does it know when to ask for help?

> Deployment unit: n-a (developer and CI tooling; never in the request path, never tenant data)
> Spec sections: 13 (metrics), 03 (OCR pipeline), 08A (privacy)
> Phase: P0 metric family. The suite exists; **no OCR run has been scored** — see §4.

## 1. Responsibility

One suite, three questions, answered per language and per document type:

1. How wrong is the text? — **CER** and **WER**, micro- and macro-averaged.
2. How confident was the engine, page by page? — the **confidence distribution**, not its mean.
3. Did the pipeline flag the pages a reviewer should see? — the **`needs_review` rate**, split
   into the rate it flagged, the rate it *failed* to flag (the unsafe direction), and the rate it
   flagged needlessly.

The suite scores a **recorded** OCR run against a dataset's annotations. It invokes no engine,
opens no socket and installs nothing: inputs are two JSONL files, output is one result record.

**Owns**
- The OCR input contract (annotation record, prediction record) and its refusals.
- The five OCR quantities above, their averaging choices, and the per-language breakdown.
- The result record this suite emits with `--json`.

**Does not own**
- Metric definitions and the reporting rule — `../../README.md`, `../../metrics/ocr.md`.
- Critical-field exact match and table structure — the `critical-fields` suite (not built).
- Throughput, pages per minute and peak RSS — the capacity model, measured on the target host.
- Baselines and the CI verdict — `../../baselines/`, `../gates/` (the latter does not exist yet).

## 2. Planned structure

```
evaluation/harness/ocr_quality/
  README.md        # this file
  __init__.py
  run.py           # run() -> result record; render / --json / --max-cer
```

Shared loading, arithmetic and the privacy guard live in `../common/`.

## 3. Interfaces & contracts

**Inbound — the dataset** (`<dataset>/ocr/annotations.jsonl`, one JSON object per line):

| field | required | meaning |
| --- | --- | --- |
| `document_id` | yes | dataset-local id, never a tenant document id |
| `page` | yes | 1-based page number; `(document_id, page)` is the pairing key |
| `language` | yes | `fr` \| `ar` \| `fr-ar` — the breakdown axis |
| `document_type` | no | enum-like label; defaults to `unspecified` |
| `reference_text` | yes | the ground-truth page text (synthetic or genuinely anonymised) |
| `needs_review_expected` | no | whether a correct pipeline should flag this page |

The dataset directory must hold a valid `MANIFEST.json`. A dataset with no recorded provenance is
**refused** (exit 3), not scored. `provenance.origin: client` is refused by name.

**Inbound — the recorded run** (`--predictions`, one JSON object per line):

| field | required | meaning |
| --- | --- | --- |
| `document_id`, `page` | yes | pairing key |
| `text` | yes | what the engine produced for that page |
| `confidence` | no | engine self-report in [0, 1]; absent means that page is out of the distribution |
| `needs_review` | no | whether the pipeline flagged the page |

Either file is rejected outright if a record carries `user_id`, `user`, `actor`, `author`,
`email`, `filename` or `file_name`. Unknown fields are ignored and never emitted.

**Outbound — the result record** (`--json`):

```
suite                ocr-quality
dataset              {id, version}                 # from the MANIFEST, nothing else
config               {normalisation, max_edit_chars, min_population, config_hash}
inputs_present       false -> every metric is the literal "unmeasured"
coverage             annotated_pages, predicted_pages, paired_pages, missing_predictions,
                     unexpected_predictions, languages_seen
overall              the block below
per_language         the same block per fr / ar / fr-ar
per_document_type    the same block per document type
confidence_histogram ten equal-width bins over [0, 1]
```

Block: `n`, `pages_scored`, `pages_excluded_oversized`, `ref_chars`, `ref_words`, `cer_micro`,
`cer_macro`, `wer_micro`, `wer_macro`, `exact_match_rate`, `needs_review_rate`,
`needs_review_miss_rate`, `needs_review_over_flag_rate`, `confidence_quantiles`.

Exit codes: `0` measured · `1` `--max-cer` breached · `2` nothing measured (inputs absent) ·
`3` dataset refused or input invalid. The suite never exits 0 because it could not run.

**Events** — none. Run by CI or an operator, never by tenant traffic.

### What each number means, and what it does not

| Measured | Definition | Must NOT be read as |
| --- | --- | --- |
| `cer_micro` | total character edits / total reference characters | readability, or a critical field being right |
| `cer_macro` | mean of per-page CER | the same as micro — one ruined page hides in micro |
| `wer_micro` | token edits / reference tokens, whitespace tokens after NFKC | a script-neutral score; for MSA the token is crude |
| `exact_match_rate` | pages whose normalised text matches exactly | a quality target; it collapses at any page length |
| `confidence_quantiles` | p1/p5/p50/p95/p99 of the engine's self-report | probability of correctness |
| `needs_review_rate` | share of pages the pipeline flagged | a defect rate — flagging is the fail-closed direction |
| `needs_review_miss_rate` | labelled-should-review pages that were **not** flagged | anything other than the number to drive to zero |

## 4. Implementation plan

- [x] Input contract, with loud refusal of per-person and content fields.
- [x] CER/WER micro and macro, per language and per document type.
- [x] Confidence quantiles and a ten-bin histogram.
- [x] `needs_review` split into flag / miss / over-flag.
- [x] `MANIFEST.json` gate: no provenance, no score.
- [x] `unmeasured` on absent inputs, and `--min-population` suppression of thin slices.
- [x] `--json`, `--out`, `--max-cer`, `--max-edit-chars`.
- [ ] Score a real OCR run and record baselines in `../../baselines/ocr-*.md`.
- [ ] Critical-field exact match and table-structure score (separate suite).
- [ ] A diacritic-insensitive MSA CER variant, as a **second** metric, never folded into this one.
- [ ] Wire into CI once `../gates/` exists.

### Measured — the harness arithmetic, not OCR quality

Run on 2026-12-02, CPython 3.12.15, dataset `harness-selftest-v1 1.0.0`,
`config_hash 0b38be85c21085a9`, against `../tests/fixtures/ocr_run_synthetic.jsonl` — a **fabricated**
run file written by hand with known, deliberate errors:

```
.venv/bin/python evaluation/harness/ocr_quality/run.py \
  --dataset evaluation/datasets/harness-selftest-v1 \
  --predictions evaluation/harness/tests/fixtures/ocr_run_synthetic.jsonl
```

| slice | n | cer_micro | wer_micro | exact | needs_review | miss |
| --- | --- | --- | --- | --- | --- | --- |
| all | 9 | 0.0120 | 0.0721 | 0.4444 | 0.2222 | 0.3333 |
| fr | 3 | 0.0085 | 0.0513 | 0.3333 | 0.3333 | 0.0000 |
| ar | 3 | 0.0182 | 0.1053 | 0.3333 | 0.0000 | 1.0000 |
| fr-ar | 3 | 0.0095 | 0.0588 | 0.6667 | 0.3333 | 0.0000 |

**These figures describe the fixture file, not any OCR engine.** They are published only as
evidence that the suite computes what it claims; the per-value arithmetic is pinned independently
by hand-checked cases in `../tests/test_ocr_quality.py`. Wall clock for all three suites together:
< 0.01 s. No baseline is derived from them.

### Unmeasured — do not infer these

- **OCR quality of anything.** No engine has been scored. Every OCR baseline reads `unmeasured`.
- **Throughput, pages per minute, peak RSS** on the 8 GB / 4 vCPU target. Not touched here.
- **Critical fields, tables, read order.** A low CER says nothing about an invoice total.
- **MSA with diacritics.** Normalisation is NFKC plus whitespace collapse only; no diacritic or
  tatweel folding, no case folding. An MSA CER measured here penalises diacritic differences.
- **Label reliability.** The self-test annotations have one author and no second annotator.
- **Pages over `--max-edit-chars`.** They are excluded and counted, never scored as 0 errors.
- **Human review.** Nothing here removes it.

## 5. Rules & constraints

- **Corpus rule.** Inputs must be synthetic, licensed or genuinely anonymised, declared in
  `MANIFEST.json`. No client document, prompt or feedback without the tenant's written instruction
  and a legal basis — and `origin: client` is refused outright.
- **Inputs may contain synthetic document text; the output never does.** CER needs a reference
  string. The guarantee is on the result record: `../common/privacy.py` rejects any string field
  that is not identifier-shaped, and `../tests/test_privacy.py` plants a sentence in every input
  field — including unknown ones — and asserts it never appears in the record.
- **`unmeasured`, never a default.** An absent input, an empty population or a slice below
  `--min-population` yields the literal `"unmeasured"`. A zero that means "nothing ran" is the
  most expensive bug an eval harness can have.
- **No single global score.** `per_language` and `per_document_type` are always emitted and always
  printed. The overall line is context, not the verdict.
- **Three rates for review, not one.** Driving `needs_review_rate` down by raising the threshold
  makes `needs_review_miss_rate` worse; both are published so that trade cannot be hidden.
- **Deterministic and offline.** Standard library only, no model, no network, no seed needed; a
  test parses every source file and fails on a forbidden import.
- Budget: < 1 s wall clock and < 100 MB RSS on the self-test set; zero provider cost. Pages beyond
  `--max-edit-chars` (default 20 000) are excluded and counted rather than stalling the suite.

## 6. Definition of Done

- [x] Input and output contract documented and versioned in this file.
- [x] Unit, edge-case and privacy tests; hand-checked arithmetic (`../tests/`).
- [x] No personal data in output; guard enforced in code and asserted in tests.
- [x] Time and memory budget stated; oversized pages bounded rather than retried.
- [x] Acceptance evidence recorded above, with the exact command and config hash.
- [x] Operator documentation: §3 exit codes; rollback is `git checkout` of this directory — the
      suite writes nothing outside the file given to `--out`.
- [x] No new store: the suite reads files and keeps no state.
- [ ] Baselines recorded — blocked on there being an OCR run to score.
- [ ] CI gate wired — blocked on `../gates/`.

## 7. Related

- [../README.md](../README.md) — the runner, gates, budgets, reproducibility rule
- [../common/README.md](../common/README.md) — loading, arithmetic, the privacy guard
- [../../baselines/](../../baselines/) — `ocr-cer`, `ocr-wer`, `ocr-page-confidence`,
  `ocr-needs-review-rate`, all `unmeasured`
- [../../datasets/](../../datasets/) — the dataset contract and `harness-selftest-v1`
- [../../README.md](../../README.md) — the four metric families and the roles table
