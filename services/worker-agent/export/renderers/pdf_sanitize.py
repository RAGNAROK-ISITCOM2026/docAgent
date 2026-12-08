"""Strip active content from an uploaded PDF before its pages go into an export.

The `original` theme copies the upload's pages. An upload is untrusted: it can carry a URI link, a
JavaScript open action, page additional-actions, form widgets that submit somewhere, embedded
files, or multimedia. None of that is part of "the document's look", and an export that a reviewer
opens must not phone home or run script. So the copy keeps the page content streams (the look)
and drops every interactive or embedding construct listed here. The citation notes this worker
adds are FreeText annotations, added after this pass, so they are never removed by it.

Removed, not neutralised: a disabled action is still an action a lenient viewer might honour.
"""

from __future__ import annotations

from typing import Any, Final

# Annotation subtypes that act, embed or play. Everything else (Text, FreeText, Highlight, Square,
# Ink, ...) is passive markup and may stay, minus any action entry it carries.
ACTIVE_ANNOTATION_SUBTYPES: Final = (
    "/Link",
    "/Widget",
    "/FileAttachment",
    "/Movie",
    "/Screen",
    "/Sound",
    "/RichMedia",
)
# Catalog entries that open, act, embed or carry forms. `/Names` goes whole: it holds the
# `/JavaScript` and `/EmbeddedFiles` trees, and its named destinations only serve the links that
# are removed anyway.
_CATALOG_KEYS: Final = ("/OpenAction", "/AA", "/AcroForm", "/Names", "/URI")
_ACTION_KEYS: Final = ("/A", "/AA")


def _strip_page(page: Any) -> None:
    page_dict = page.get_object()
    if "/AA" in page_dict:
        del page_dict["/AA"]
    annotations = page_dict.get("/Annots")
    if annotations is None:
        return
    for reference in annotations.get_object():
        annotation = reference.get_object()
        if not hasattr(annotation, "keys"):
            continue
        for key in _ACTION_KEYS:
            if key in annotation:
                del annotation[key]


def strip_active_pages(writer: Any) -> None:
    """Drop active annotations and every page / annotation action from the pages copied so far."""
    writer.remove_annotations(subtypes=ACTIVE_ANNOTATION_SUBTYPES)
    for page in writer.pages:
        _strip_page(page)


def strip_active_catalog(writer: Any) -> None:
    """Drop open actions, forms, the names tree (JavaScript, embedded files) from the catalog."""
    root = writer.root_object
    for key in _CATALOG_KEYS:
        if key in root:
            del root[key]


__all__ = ["ACTIVE_ANNOTATION_SUBTYPES", "strip_active_catalog", "strip_active_pages"]
