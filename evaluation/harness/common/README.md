# harness/common — Loading, arithmetic and the privacy guard every suite shares

> Deployment unit: n-a (developer and CI tooling; never in the request path, never tenant data)
> Spec sections: 13 (metrics), 08A (privacy)
> Phase: P0. Built and tested; see §4.

## 1. Responsibility

Three rules are too important to re-implement per suite, so they live here once:

1. **An absent or empty input yields `unmeasured`, never a default.** A zero that means "nothing
   ran" is the most expensive mistake an evaluation harness can make, so `rate()` and `mean()`
   return the literal string `"unmeasured"` rather than `0.0`.
2. **A dataset with no recorded provenance is refused, not scored.** `dataset.py` is the
   harness-side gate on `MANIFEST.json`.
3. **A result record may hold identifiers, labels and numbers only.** `privacy.py` enforces the
   shape of every string a record can contain.

Plus the arithmetic the suites have in common: Levenshtein distance, quantiles, histograms, text
normalisation, and JSONL loading with required/forbidden keys.

**Owns**
- `records.py` — loading, `unmeasured`, rates, means, quantiles, histograms, normalisation,
  bounded edit distance.
- `privacy.py` — the output guard and its violation report.
- `dataset.py` — the `MANIFEST.json` gate and the `dataset_ref()` projection.

**Does not own**
- Any metric. Nothing here knows what CER or MRR means.
- The full dataset schema check — `../../datasets/validate_manifest.py` (pydantic, CI).
- `structure_selection/`, which predates this module and is intentionally self-contained.

## 2. Planned structure

```
evaluation/harness/common/
  README.md        # this file
  __init__.py
  records.py       # load_jsonl, rate, mean, quantiles, histogram, normalise_text, edit_distance
  privacy.py       # find_free_text, assert_no_free_text
  dataset.py       # load_manifest, dataset_ref, DatasetRefused
```

## 3. Interfaces & contracts

**`records.py`**

| symbol | contract |
| --- | --- |
| `UNMEASURED` | the literal `"unmeasured"`; appears in JSON output verbatim |
| `load_jsonl(path, *, required_keys, forbidden_keys)` | one object per line; `#` and blank lines skipped; raises `InputError` naming the file and line |
| `rate(num, den, *, min_population=1)` | `UNMEASURED` when `den <= 0` or `den < min_population`, else rounded to 4 dp |
| `mean(values, *, min_population=1)` | same rule over a sequence |
| `quantiles(values, probes)` | nearest-rank; `{"p50": …}`; `UNMEASURED` per probe on an empty input |
| `histogram(values, *, bins=10)` | equal-width bins over [0, 1], clamped; keys like `"0.0-0.1"` |
| `normalise_text(text)` | NFKC + whitespace collapse. **No** case folding, **no** Arabic diacritic or tatweel stripping |
| `edit_distance(a, b, *, cap=20000)` | Levenshtein over any sequence; `None` when either side exceeds `cap` |
| `InputError` | malformed or forbidden input; suites surface it as exit 3 |

**`privacy.py`**

| symbol | contract |
| --- | --- |
| `MAX_STRING_LENGTH` | 64 |
| `find_free_text(record)` | every violating string leaf **and key**, as `{path, reason, length, digest}` — the offending text is **never** returned |
| `assert_no_free_text(record)` | raises `ValueError` with a count and the paths, and no text |

A string passes only if it is non-empty-safe, ≤ 64 characters, contains no whitespace, and uses
only `A-Z a-z 0-9 . _ : > | - +`. Note the absence of `@`, `/` and any space: an email address, a
filename and a sentence of OCR output each fail on more than one count.

**`dataset.py`**

| symbol | contract |
| --- | --- |
| `load_manifest(dir)` | returns the manifest, or raises `DatasetRefused` |
| `dataset_ref(manifest)` | `{"id", "version"}` — the only part of a manifest that may reach a result record |
| `DatasetRefused` | absent/invalid manifest, missing provenance field, `origin: client`, an unknown origin, real material without a written instruction and legal basis, or `personal_data_present: true` |

**Events** — none.

## 4. Implementation plan

- [x] `records.py` with the `unmeasured` rule and the population threshold.
- [x] `edit_distance` with prefix/suffix trim, two-row DP and a hard cap.
- [x] `privacy.py` shape guard over leaves *and* keys, reporting a digest rather than the text.
- [x] `dataset.py` minimal provenance gate, standard library only.
- [x] Tests: 25 in `../tests/test_records.py`, 11 on the guard shape and 4 canary tests in
      `../tests/test_privacy.py`, 19 on the manifest gate in `../tests/test_dataset_contract.py`.
- [ ] Migrate `structure_selection/` onto these helpers — deliberately **not** done: that suite is
      out of scope for this change and its numbers are already published against its own code.

### Measured

`edit_distance`, `rate`, `mean`, `quantiles`, `histogram` and `normalise_text` are pinned against
hand-computed values (for example `edit_distance("kitten", "sitting") == 3`). The whole harness
test suite runs in **0.2 s** on CPython 3.12.15.

### Unmeasured — do not infer these

- **Diacritic-insensitive comparison.** `normalise_text` does not fold Arabic diacritics or
  tatweel, and does not case-fold. A CER computed through it penalises those differences; a
  diacritic-insensitive variant would be a *different* metric with its own baseline file.
- **Provenance beyond shape.** The privacy guard bounds what a string may *look like*, not where
  it came from. A single surname with no space would pass the shape check. Provenance is bounded
  separately, by each suite building its record from enums, ids and numbers only, and by the
  canary tests in `../tests/test_privacy.py` that plant a sentence in every input field and assert
  it never reaches the output.
- **Cost of a very large page.** The cap bounds it; the actual cost curve has not been profiled.

## 5. Rules & constraints

- **Standard library only.** No pydantic, no YAML, no network-capable module. A test parses every
  file in this directory and fails on a forbidden import. YAML is deliberately absent: PyYAML is
  not in the project venv, so every machine-read file in `evaluation/` is JSON or JSONL.
- **`unmeasured` is a value, not an error.** It is emitted in the record so a reader and a CI gate
  can both tell "nothing measured" from "measured zero".
- **A forbidden key is an error, not a dropped field.** Silently ignoring `user_id` would let a
  per-person trace enter the pipeline unnoticed.
- **The guard never echoes what it caught.** A guard that printed the text it rejected would leak
  it into the CI log it exists to protect; it reports a path, a reason, a length and a digest.
- **`dataset.py` duplicates part of `validate_manifest.py` on purpose.** The harness must refuse an
  unprovenanced corpus at run time even when the CI check was not run, and it must do so without
  taking a dependency.

## 6. Definition of Done

- [x] Every public symbol documented with its contract in §3.
- [x] Unit and edge-case tests, including empty, thin, oversized and malformed inputs.
- [x] No personal data in any output; the guard is itself tested.
- [x] Bounds defined: string length, bin count, edit-distance cap.
- [x] Acceptance evidence: 175 harness tests pass in 0.2 s (see `../tests/README.md`).
- [x] Operator documentation: these are libraries; rollback is `git checkout` of this directory.
- [x] No new store, no state, no file written.

## 7. Related

- [../README.md](../README.md) — the runner, gates, budgets, reproducibility rule
- [../ocr_quality/](../ocr_quality/) · [../rag_quality/](../rag_quality/) ·
  [../agent_quality/](../agent_quality/) — the three consumers
- [../tests/README.md](../tests/README.md) — the test suite and its counts
- [../../datasets/README.md](../../datasets/README.md) — the dataset contract and MANIFEST schema
