"""Fixture set for the structure-selection suite: synthetic subjects with their expected labels.

Corpus provenance: every subject below was written for this harness. No client document, prompt
or feedback is used, so no tenant instruction or legal basis is required (evaluation/README §5).
Labels are the intent and domain a reviewer would assign to the question, not what the current
implementation happens to return.
"""

from __future__ import annotations

from typing import NamedTuple

FIXTURE_SET_ID = "structure-selection-subjects-v1"


class Case(NamedTuple):
    case_id: str
    language: str  # the language the detector is expected to report
    text: str
    expected_intent: str
    expected_domain: str
    expect_baseline: bool = (
        False  # deliberately ambiguous: the confidence gate should fire
    )


# The profile handed to select_structure for every case: rich enough that no degradation
# branch fires, so this suite measures selection from the subject and nothing else.
NEUTRAL_PROFILE_SPEC = {
    "chunk_count": 6,
    "distinct_documents": 3,
    "chunks_with_dates": 3,
    "numeric_dense_chunks": 1,
    "max_score": 0.9,
    "languages": ("en", "fr"),
}


CASES: tuple[Case, ...] = (
    # ------------------------------------------------------------------ French
    Case(
        "fr-sum-01",
        "fr",
        "Résume les points clés du rapport annuel.",
        "summarize",
        "general",
    ),
    Case(
        "fr-sum-02",
        "fr",
        "Fais une synthèse du dossier médical du patient.",
        "summarize",
        "medical",
    ),
    Case(
        "fr-sum-03",
        "fr",
        "Résume la demande administrative de permis de construire.",
        "summarize",
        "administrative",
    ),
    Case(
        "fr-cmp-01",
        "fr",
        "Compare les deux contrats de prestation.",
        "compare",
        "legal",
    ),
    Case(
        "fr-cmp-02",
        "fr",
        "Quelles sont les différences entre les deux budgets prévisionnels ?",
        "compare",
        "finance",
    ),
    Case(
        "fr-aud-01",
        "fr",
        "Audite la conformité du contrat aux obligations légales.",
        "audit",
        "legal",
    ),
    Case(
        "fr-aud-02",
        "fr",
        "Vérifie la conformité des écritures comptables.",
        "audit",
        "finance",
    ),
    Case(
        "fr-ext-01",
        "fr",
        "Extrais les montants et les dates d'échéance des factures.",
        "extract",
        "finance",
    ),
    Case(
        "fr-ext-02",
        "fr",
        "Extrais les paramètres de configuration du système.",
        "extract",
        "technical",
    ),
    Case(
        "fr-tim-01",
        "fr",
        "Établis la chronologie des événements de l'incident.",
        "timeline",
        "technical",
    ),
    Case(
        "fr-rsk-01",
        "fr",
        "Quels sont les risques juridiques de cette clause ?",
        "risk",
        "legal",
    ),
    Case(
        "fr-prc-01",
        "fr",
        "Décris la procédure de recrutement étape par étape.",
        "procedure",
        "hr",
    ),
    Case(
        "fr-dec-01",
        "fr",
        "Faut-il signer cet avenant ? Donne une recommandation.",
        "decision",
        "legal",
    ),
    Case("fr-amb-01", "fr", "le dossier", "unknown", "general", True),
    Case("fr-amb-02", "fr", "ce document, voir plus tard", "unknown", "general", True),
    # ------------------------------------------------- Modern Standard Arabic
    Case(
        "ar-sum-01",
        "ar",
        "لخص النقاط الرئيسية في التقرير السنوي",
        "summarize",
        "general",
    ),
    Case("ar-sum-02", "ar", "قدم ملخصا للملف الطبي للمريض", "summarize", "medical"),
    Case("ar-sum-03", "ar", "لخص اتفاقية العمل الجماعية", "summarize", "hr"),
    Case(
        "ar-sum-04", "ar", "لخص الوثيقة التقنية لهندسة النظام", "summarize", "technical"
    ),
    Case("ar-cmp-01", "ar", "قارن بين عقدي الخدمات", "compare", "legal"),
    Case(
        "ar-cmp-02",
        "ar",
        "ما هي الفروق بين الموازنتين التقديريتين",
        "compare",
        "finance",
    ),
    Case(
        "ar-aud-01",
        "ar",
        "راجع مدى مطابقة العقد للالتزامات القانونية",
        "audit",
        "legal",
    ),
    Case("ar-aud-02", "ar", "دقق في القيود المحاسبية", "audit", "finance"),
    Case(
        "ar-ext-01",
        "ar",
        "استخرج المبالغ وتواريخ الاستحقاق من الفواتير",
        "extract",
        "finance",
    ),
    Case(
        "ar-tim-01", "ar", "اعد الجدول الزمني لاحداث الحادثة", "timeline", "technical"
    ),
    Case("ar-rsk-01", "ar", "ما هي المخاطر القانونية لهذا الشرط", "risk", "legal"),
    Case("ar-prc-01", "ar", "اشرح اجراءات التوظيف خطوة بخطوة", "procedure", "hr"),
    Case(
        "ar-dec-01",
        "ar",
        "هل ينبغي التوقيع على هذا الملحق قدم توصية",
        "decision",
        "legal",
    ),
    Case("ar-amb-01", "ar", "الملف", "unknown", "general", True),
    Case("ar-amb-02", "ar", "هذه الوثيقة لاحقا", "unknown", "general", True),
    # ----------------------------------------------------------------- English
    Case(
        "en-sum-01",
        "en",
        "Summarise the key points of the annual report.",
        "summarize",
        "general",
    ),
    Case(
        "en-sum-02",
        "en",
        "Give me a summary of the patient's medical file.",
        "summarize",
        "medical",
    ),
    Case(
        "en-sum-03",
        "en",
        "Summarise the collective bargaining agreement.",
        "summarize",
        "hr",
    ),
    Case("en-cmp-01", "en", "Compare the two service contracts.", "compare", "legal"),
    Case(
        "en-cmp-02",
        "en",
        "What are the differences between the two forecast budgets?",
        "compare",
        "finance",
    ),
    Case(
        "en-aud-01",
        "en",
        "Audit the contract's compliance with its legal obligations.",
        "audit",
        "legal",
    ),
    Case(
        "en-aud-02",
        "en",
        "Check the accounting entries for compliance.",
        "audit",
        "finance",
    ),
    Case(
        "en-ext-01",
        "en",
        "Extract the amounts and due dates from the invoices.",
        "extract",
        "finance",
    ),
    Case(
        "en-ext-02",
        "en",
        "Extract the reference numbers from the administrative decision.",
        "extract",
        "administrative",
    ),
    Case(
        "en-tim-01",
        "en",
        "Build a timeline of the incident events.",
        "timeline",
        "technical",
    ),
    Case(
        "en-rsk-01", "en", "What are the legal risks in this clause?", "risk", "legal"
    ),
    Case(
        "en-prc-01",
        "en",
        "Describe the recruitment procedure step by step.",
        "procedure",
        "hr",
    ),
    Case(
        "en-dec-01",
        "en",
        "Should we sign this amendment? Give a recommendation.",
        "decision",
        "legal",
    ),
    Case("en-amb-01", "en", "the file", "unknown", "general", True),
    Case("en-amb-02", "en", "this document, later", "unknown", "general", True),
)
