# 0009 - English as the documentation language, with French proper nouns preserved
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, documentation owner, privacy officer
Spec sections: 00, 12, 14
Phase: P0

## Context

The design source [`../../docagent.html`](../../docagent.html) is written in French. The repository's
documentation is written in English. Both facts are permanent: the source is read-only history and
is never edited to match a later decision, while the engineering documentation has to be readable by
the people who maintain the code.

A straight translation would be the obvious approach and it is the wrong one, because a handful of
terms in the source are not French words that happen to need translating — they are the names of
things. *Document IR*, *Evidence Pack*, *Decision Maker*, *Privacy Center* and *quarantaine* name
specific objects with specific contracts, and the third-party components (OCRia-nano-1, LiteParse,
Tinyauth, VersityGW, Qdrant, LangGraph, RAGAS, Alloy, LiteLLM) are products. Translating *Evidence
Pack* to "dossier de preuves" in one document and back in another is how a single contract acquires
two names and then two slightly different meanings.

There is a second, less obvious reason. Several terms in this system are *defined* by the source's own
phrasing — *quarantine* is not a mood but a state that *"fails closed"*, `needs_review` is a
per-page state, and *fail closed* itself is a rule with four named consequences. Keeping the term
stable is what keeps the definition citable back to the section that imposed it.

The repository is where this is already settled rather than argued:
[`../glossary.md`](../glossary.md) carries each preserved term with its English gloss and marks
whether it came from the source or was introduced here, and [`../spec-index.md`](../spec-index.md)
maps the source's sections `00..14` to the folders that expand them. The folder README convention —
the same seven sections everywhere, with a `> Spec sections:` header — is what makes the mapping
checkable instead of aspirational.

Note that this decision governs **documentation**, not product UI. Section 12 describes a
tenant-facing Privacy Center and notices that must be readable by data subjects, and the web
application carries its own message catalogue
([`../../apps/web/messages/`](../../apps/web/messages/)) with French, Arabic and RTL support. The
language a notice is served in is a legal and UX question, not an engineering-documentation one.

## Decision

All documentation in this repository is written in English prose, with French and domain proper nouns
preserved verbatim — Document IR, Evidence Pack, Decision Maker, Privacy Center, quarantine, and the
component names — each carrying a glossary entry; the French source stays French and read-only.

## Options rejected

- **French documentation throughout, matching the source** — would keep one language but narrows the
  pool of contributors and reviewers, and leaves English-named code identifiers (`needs_review`,
  `evidence_pack`, `tenant_id`) described in French prose, which is the worst of both.
- **Full translation, including the proper nouns** — breaks the link back to the source. A reader
  cannot find *"dossier de preuves"* in `docagent.html`, so the citation chain from a document to the
  section that imposed its rule is severed, and `spec-index.md` stops working as a map.
- **Bilingual documents, every section in both languages** — doubles the maintenance surface and
  guarantees drift: the two halves diverge at the first change made in a hurry, and then nobody knows
  which half is current.
- **Editing the French source to align it with later decisions** — explicitly refused by the
  documentation rules: *"`docagent.html` est en lecture seule ; une décision ultérieure devient un
  ADR"*. The source is evidence of what was decided and when; a later decision becomes a record like
  this one, not a quiet revision of history.
- **No glossary, relying on convention** — a preserved term with no written gloss is folklore. The
  rule that a new term needs a glossary entry in the same change is what keeps the vocabulary from
  growing a second dialect.

## Consequences

**Easier.** Documentation and code use the same vocabulary, so a term in a README and an identifier
in a module are the same thing. Any statement in a document can be traced to a source section through
[`../spec-index.md`](../spec-index.md), and reviewers can check the citation rather than trust it.

**Harder.** Every contributor must know which terms are preserved and which are ordinary words, and
there is a real temptation to translate a proper noun in passing. Mixed-language prose also needs
care to stay readable — the preserved nouns have to sit naturally in English sentences rather than be
dropped in as quotations.

**Must now be watched.**
- That [`../glossary.md`](../glossary.md) gains an entry in the same change as any new term.
- That a preserved term is never silently translated, and never gains a second spelling.
- That [`../spec-index.md`](../spec-index.md) still agrees with the `> Spec sections:` headers in
  every folder README; the index documents the shell command that regenerates and compares them, so
  this is checkable rather than a matter of vigilance.
- That no document drifts into claiming something is built. The repository's three-state vocabulary —
  *specified*, *implemented*, *deployed* — is part of this decision: a sentence that cannot be
  attributed to one of the three does not belong in a document here.

## Compliance impact

No store, no sub-processor, no transfer, and no DPIA screening change.

Two documentation rules are nonetheless compliance controls and this ADR carries them. First, **no
personal data in documentation**: no real document names, no excerpts, no emails, no tenant
identities, no endpoints that would identify a customer — examples are synthetic, and credentials
appear only as environment variable *names*. Second, **no compliance claim**: documents under
[`../compliance/`](../compliance/) state requirements to implement, and no document in this
repository asserts that DocAgent is GDPR-compliant, because that is a conclusion for the operator and
each tenant to reach with legal advice, not a property of a README.

The separate question of which language a **data subject** is addressed in is a genuine obligation —
information under Articles 13 and 14 must be intelligible to the person receiving it — and it belongs
to the Privacy Center texts and the application's message catalogues, not to this ADR.

## Verification

- [`../glossary.md`](../glossary.md) — every preserved proper noun, its gloss, and its origin.
- [`../spec-index.md`](../spec-index.md) — the section-to-folder map, with the command that
  regenerates it from the folder READMEs so drift is detectable.
- [`../README.md`](../README.md) — the documentation rules this ADR ratifies, including the
  specified / implemented / deployed vocabulary.
- Review of each pull request touching `docs/`: terminology, no personal data, no compliance claim,
  and every relative link resolving.

## Related

- [`README.md`](README.md) — the ADR format and the rule that an ADR carries no personal data
- [`template.md`](template.md) — the template that encodes these constraints
- [`../README.md`](../README.md) — the documentation map (spec 00, 14)
- [`../../docagent.html`](../../docagent.html) — the French source, read-only
