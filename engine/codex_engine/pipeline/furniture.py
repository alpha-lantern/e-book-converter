"""
Furniture stage: remove running headers, footers and page numbers.

SKELETON (orchestrator): identity. Workstream A replaces it.
"""
from __future__ import annotations

from .ir import Document


def strip_furniture(doc: Document) -> Document:
    return doc
