# lexicons — per-language cue tables for subject analysis

> Deployment unit: worker-agent
> Spec sections: 06, 13 (annotated French / Modern Standard Arabic / bilingual dataset)
> Phase: P2 — library only. P0 is not done: no API, no OCR worker, no store. Nothing here
> runs in production yet.

## 1. Responsibility

The vocabulary that `../subject.py` matches a user question against: which words and phrases
suggest which `SubjectIntent` and which `SubjectDomain`, which words are function words, and
which words tell French from English. One module per language — `fr.py`, `ar.py`, `en.py` —
containing data and nothing else, so a linguist can review and extend a table without reading
the matcher.

**Owns**
- `INTENT_CUES` and `DOMAIN_CUES` per language, keyed by `SubjectIntent` / `SubjectDomain` values.
- `STOPWORDS`: pruned from `Subject.entities` only.
- `DETECTION_STOPWORDS`: the discriminative subset used for FR-vs-EN language detection.
- `CLITIC_PREFIXES`: agglutinated prefixes stripped before matching (Arabic only).
- `QUERY_TERMS`: retrieval terms per `structurer.query.*` key from the template registry.
- `__init__.py`: the registry, `resolve_query_terms()`, and validation of every table
  against the enums and against the other languages at import time.

**Does not own**
- Normalisation, scoring, confidence, entity extraction, language detection — `../subject.py`.
- Template choice and section outlines — `../templates/`, `../selector.py`, `../adapt.py`.
- Any embedding, retrieval or model call. Nothing here touches the network.

## 2. Planned structure

```
lexicons/
  __init__.py   # Lexicon dataclass, LEXICONS registry, import-time validation
  fr.py         # French cues, stopwords, detection stopwords
  ar.py         # Modern Standard Arabic cues; CLITIC_PREFIXES
  en.py         # English cues, stopwords, detection stopwords
```

## 3. Interfaces & contracts

```python
@dataclass(frozen=True, slots=True)
class Lexicon:
    language: str  # "fr" | "ar" | "en"
    intent_cues: dict[str, tuple[str, ...]]  # SubjectIntent value -> cues, minus "unknown"
    domain_cues: dict[str, tuple[str, ...]]  # SubjectDomain value -> cues, minus "general"
    stopwords: frozenset[str]
    detection_stopwords: frozenset[str]
    clitic_prefixes: tuple[str, ...]
    query_terms: dict[str, tuple[str, ...]]  # evidence_query key -> retrieval terms


LEXICONS: dict[str, Lexicon]
SUPPORTED_LANGUAGES: tuple[str, ...]  # ("ar", "en", "fr")
QUERY_KEYS: frozenset[str]  # the 13 keys every language must answer
QUERY_KEY_PREFIX: str  # "structurer.query."
LexiconDefinitionError  # DocAgentError; raised at import on a bad table


def resolve_query_terms(key: str, *, language: str) -> tuple[str, ...]: ...
```

**`resolve_query_terms(key, *, language)`** is the lookup the retrieval step uses to turn a
`SectionSpec.evidence_query` into terms. It accepts the full key
(`structurer.query.steps_and_order`) or the bare name, and raises `StructureSelectionError`
on an unknown key or language — a section whose refinement query cannot be built must not
retrieve unrefined. The key is static registry
data, never derived from the question, so neither a user nor a document can steer retrieval
through it. `QUERY_KEY_PREFIX` duplicates `templates.definitions.QUERY_KEY_PREFIX` rather than
importing it, so this data package depends on nothing; a test asserts the two stay equal and that
every key in `TEMPLATE_REGISTRY` resolves in all three languages.

Tables are stored unfolded, exactly as written. `../subject.py` folds them once at import.

**How a cue is matched** (the whole convention a reviewer needs):

| You write | It matches |
| --- | --- |
| `"risqu"` (>= 5 chars) | any token starting with it: risque, risques, risqué |
| `"tva"` (< 5 chars) | that token only — list inflected forms yourself |
| `"contrat de travail"` | three consecutive tokens, each by the rule above |
| `"عقد"` + `CLITIC_PREFIXES` | العقد, وعقد, للعقد — one clitic is stripped before comparing |

Accents, Arabic diacritics, tatweel and letter variants are irrelevant: both the question and
the cue are folded the same way, so write cues in natural spelling.

Weights are not in the table. A multi-word cue scores above a one-word cue, and a cue in the
first few tokens gets a bonus — the named constants live in `../subject.py`.

## 4. Implementation plan

### P2
- [x] Three tables covering all 8 classifiable intents and all 6 specific domains.
- [x] Import-time validation: unknown key, missing key, blank, untrimmed or duplicate cue.
- [x] Arabic clitic list, validated against the normalisation in `../subject.py`.
- [x] `QUERY_TERMS` for all 13 registry keys in all three languages, plus the resolver.
- [ ] Review pass by a French and an MSA speaker on the annotated evaluation dataset.
- [ ] Per-cue hit counts from the evaluation harness, to retire cues that never fire.

### P3
- [ ] Bilingual FR/AR questions scored against both tables instead of the dominant script only.
- [ ] Tenant-supplied domain vocabulary, as data under the same validation — never as code.

## 5. Rules & constraints

- **Data only.** No imports beyond `__future__`, no function, no I/O, no network, no condition.
- A cue table is **not** an instruction channel. Adding a cue changes a score; it can never
  grant a permission, pick a tool, choose a provider, or remove a human review.
- `unknown` and `general` take no cues: they are the fallbacks, and a cue would make them
  unreachable. Validation refuses them.
- `DETECTION_STOPWORDS` entries must be non-words in the other Latin language — an entry
  valid in both French and English makes detection worse, not better.
- Never put a question, a document excerpt, a tenant name or any personal data in a table.
  These files are versioned, world-readable within the repo, and logged by cue id in metrics.
- Changing a cue changes classification for every tenant: it is a reviewed change with a test,
  never a hotfix.
- Keep French and Arabic domain nouns as they are. Do not translate them into English.

## 6. Definition of Done

- [x] Every table declares every intent and domain key; enforced at import and in tests.
- [x] No cue folds away to an empty token (`test_no_cue_folds_away_to_nothing`).
- [x] A typo in a key raises `LexiconDefinitionError` at import, not at analysis time.
- [x] Every `evidence_query` key in `TEMPLATE_REGISTRY` resolves in all three languages.
- [x] One intent case and one domain case per language in `../tests/test_subject.py`.
- [x] Deterministic: tables are ordered tuples, iterated in enum order; no set iteration.
- [ ] Cue hit rate and per-language intent accuracy recorded on the evaluation dataset.
- [x] No store and no personal data introduced, so the retention and erasure tables are unchanged.

## 7. Related

- `../subject.py` — the matcher: folding, scoring, confidence, entities, language detection.
- `../selector.py` — consumes `Subject.intent` / `.domain`; treats confidence < 0.45 as baseline.
- `../templates/` — owns the `structurer.query.*` keys that `resolve_query_terms()` answers.
  There is deliberately no `MEDICAL` template (Sensitive, no DPIA); a medical subject is still
  classified `MEDICAL` and the registry's fallback chain handles the gap, so it stays visible.
- `../tests/test_subject.py` — table integrity and per-language coverage.
- `../../../../evaluation/` — annotated FR / MSA / bilingual dataset behind the review pass.
- `services/shared/docagent_shared/subject.py` — `SubjectIntent`, `SubjectDomain`, `Subject`.
