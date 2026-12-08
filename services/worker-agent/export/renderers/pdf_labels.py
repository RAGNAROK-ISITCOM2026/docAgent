"""Readable wording for a designed PDF: section titles, status badges, proof labels, notes.

The DOCX/JSON/CSV artifacts keep the i18n key (`report.section.findings`) because their reader is
a program or the UI. A PDF is read by a person, so printing a raw key there is a defect: this
module maps the keys the report pipeline actually emits to fr / ar / en wording, falls back to a
humanised section id for a key it does not know, and never echoes a dotted key.

Pure data and lookups. No document text passes through here except the section id, which is a
machine identifier (`^[a-z][a-z0-9_]*$` in the structurer catalogue).
"""

from __future__ import annotations

from typing import Final

_TITLE_PREFIX: Final = "report.section."

SUPPORTED_LANGUAGES: Final = ("fr", "ar", "en")
FALLBACK_LANGUAGE: Final = "en"

# Keyed by the last segment of the title key (`report.section.<name>` or `<name>.title`): the
# structurer builds every title key as TITLE_KEY_PREFIX + section id, so the id is the name.
_SECTION_TITLES: Final[dict[str, dict[str, str]]] = {
    "executive_summary": {"fr": "Synthèse", "ar": "الملخص التنفيذي", "en": "Executive summary"},
    "summary": {"fr": "Résumé", "ar": "الملخص", "en": "Summary"},
    "context": {"fr": "Contexte", "ar": "السياق", "en": "Context"},
    "findings": {"fr": "Constats", "ar": "النتائج", "en": "Findings"},
    "comparison": {"fr": "Comparaison", "ar": "المقارنة", "en": "Comparison"},
    "timeline": {"fr": "Chronologie", "ar": "التسلسل الزمني", "en": "Timeline"},
    "risks": {"fr": "Risques", "ar": "المخاطر", "en": "Risks"},
    "obligations": {"fr": "Obligations", "ar": "الالتزامات", "en": "Obligations"},
    "figures": {"fr": "Chiffres clés", "ar": "الأرقام الرئيسية", "en": "Key figures"},
    "procedure": {"fr": "Procédure", "ar": "الإجراء", "en": "Procedure"},
    "recommendations": {"fr": "Recommandations", "ar": "التوصيات", "en": "Recommendations"},
    "open_questions": {"fr": "Questions ouvertes", "ar": "أسئلة مفتوحة", "en": "Open questions"},
    "sources": {"fr": "Sources", "ar": "المصادر", "en": "Sources"},
    "appendix": {"fr": "Annexe", "ar": "ملحق", "en": "Appendix"},
    "extracted_fields": {
        "fr": "Champs extraits",
        "ar": "الحقول المستخرجة",
        "en": "Extracted fields",
    },
    "missing_fields": {"fr": "Champs manquants", "ar": "الحقول الناقصة", "en": "Missing fields"},
}

# Whole body lines the report pipeline writes as an i18n key (`export/report.py`). Printed as a
# short note instead of the key; the line is a marker, never prose.
_BODY_NOTES: Final[dict[str, dict[str, str]]] = {
    "report.section.no_evidence": {
        "fr": "Aucune preuve trouvée pour cette section.",
        "ar": "لم يُعثر على أي دليل لهذا القسم.",
        "en": "No evidence was found for this section.",
    },
    "report.section.partial_evidence": {
        "fr": "Preuves partielles : cette section n'est que partiellement étayée.",
        "ar": "أدلة جزئية: هذا القسم مدعوم جزئيًا فقط.",
        "en": "Partial evidence: this section is only partly supported.",
    },
    "report.section.evidence_truncated": {
        "fr": "Note : les preuves ont été tronquées pour respecter le budget du rapport.",
        "ar": "ملاحظة: اختُصرت الأدلة للالتزام بميزانية التقرير.",
        "en": "Note: the evidence was truncated to fit the report budget.",
    },
}

_LABELS: Final[dict[str, dict[str, str]]] = {
    "report": {"fr": "Rapport", "ar": "تقرير", "en": "Report"},
    "contents": {"fr": "Sommaire", "ar": "المحتويات", "en": "Contents"},
    "run": {"fr": "Exécution", "ar": "التشغيل", "en": "Run"},
    "date": {"fr": "Date", "ar": "التاريخ", "en": "Date"},
    "locale": {"fr": "Langue", "ar": "اللغة", "en": "Locale"},
    "template": {"fr": "Modèle", "ar": "القالب", "en": "Template"},
    "structure": {"fr": "Structure", "ar": "البنية", "en": "Structure"},
    "sources": {"fr": "Sources citées", "ar": "المصادر المستشهد بها", "en": "Cited sources"},
    "document": {"fr": "Document", "ar": "المستند", "en": "Document"},
    "version": {"fr": "Version", "ar": "الإصدار", "en": "Version"},
    "page": {"fr": "Page", "ar": "الصفحة", "en": "Page"},
    "block": {"fr": "Bloc", "ar": "الكتلة", "en": "Block"},
    "proof": {"fr": "Preuve de validation", "ar": "إثبات التحقق", "en": "Validation proof"},
    "review": {"fr": "Revue humaine", "ar": "المراجعة البشرية", "en": "Human review"},
    "decision": {"fr": "Décision", "ar": "القرار", "en": "Decision"},
    "decided_at": {"fr": "Décidée le", "ar": "تاريخ القرار", "en": "Decided at"},
    "validation": {"fr": "Validation", "ar": "التحقق", "en": "Validation"},
    "schema": {"fr": "Schéma", "ar": "المخطط", "en": "Schema"},
    "valid": {"fr": "valide", "ar": "صالح", "en": "valid"},
    "invalid": {"fr": "invalide", "ar": "غير صالح", "en": "invalid"},
    "approve": {"fr": "approuvé", "ar": "موافق عليه", "en": "approved"},
    "reject": {"fr": "rejeté", "ar": "مرفوض", "en": "rejected"},
    "request_changes": {
        "fr": "modifications demandées",
        "ar": "طُلبت تعديلات",
        "en": "changes requested",
    },
    "supported": {"fr": "Étayée", "ar": "مدعوم", "en": "Supported"},
    "partial": {"fr": "Partielle", "ar": "جزئي", "en": "Partial"},
    "unsupported": {"fr": "Non étayée", "ar": "غير مدعوم", "en": "Unsupported"},
    "unsupported_note": {
        "fr": "Section non étayée : aucune affirmation de cette section ne repose sur une preuve.",
        "ar": "قسم غير مدعوم: لا يستند أي ادعاء في هذا القسم إلى دليل.",
        "en": "Unsupported section: no claim in this section rests on evidence.",
    },
    "appendix_title": {
        "fr": "Rapport DocAgent (annexe)",
        "ar": "تقرير DocAgent (ملحق)",
        "en": "DocAgent report (appendix)",
    },
    "cited_here": {"fr": "Cité ici", "ar": "مستشهد به هنا", "en": "Cited here"},
}


def language_of(locale: str) -> str:
    """`fr-FR` -> `fr`; anything this module has no wording for reads in English."""
    language = locale.strip().lower().split("-")[0]
    return language if language in SUPPORTED_LANGUAGES else FALLBACK_LANGUAGE


def label(key: str, locale: str) -> str:
    """A fixed label. An unknown key is a programming error, so it raises rather than printing."""
    return _LABELS[key][language_of(locale)]


def humanise(identifier: str) -> str:
    """`open_questions` -> `Open questions`. Identifiers only; never called on document text."""
    words = identifier.replace(".", " ").replace("_", " ").replace("-", " ").split()
    if not words:
        return ""
    phrase = " ".join(words)
    return phrase[0].upper() + phrase[1:]


def _title_name(title_key: str) -> str:
    name = title_key.removeprefix(_TITLE_PREFIX)
    name = name.removesuffix(".title")
    return name


def section_title(title_key: str, section_id: str, locale: str) -> str:
    """Translated title for a known key; otherwise the humanised section id, never the key."""
    known = _SECTION_TITLES.get(_title_name(title_key)) or _SECTION_TITLES.get(section_id)
    if known is not None:
        return known[language_of(locale)]
    return humanise(section_id) or humanise(_title_name(title_key).split(".")[-1])


def body_note(line: str, locale: str) -> str | None:
    """The note a marker line stands for, or None when the line is ordinary body text."""
    notes = _BODY_NOTES.get(line.strip())
    return None if notes is None else notes[language_of(locale)]


__all__ = [
    "FALLBACK_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "body_note",
    "humanise",
    "label",
    "language_of",
    "section_title",
]
