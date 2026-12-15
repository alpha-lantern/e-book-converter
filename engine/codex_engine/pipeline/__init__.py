"""
v2 conversion pipeline: PDF -> CodexManifest in explicit, separately tested stages.

    extract.extract_document(pdf_path)          -> ir.Document
    furniture.strip_furniture(doc)              -> ir.Document   (headers/footers/page numbers removed)
    layout.reading_order(doc)                   -> list[ir.ReadingItem]
    structure.build_blocks(items, doc)          -> list[ir.StructBlock]
    assemble.to_manifest(blocks, doc, name)     -> assemble.Assembled(manifest, assets)

Every stage function keeps the signature above; see ir.py for the data contract.
"""
from __future__ import annotations

from pathlib import Path

from . import assemble, extract, furniture, layout, structure
from .assemble import Assembled

__all__ = ["run", "Assembled"]


def run(pdf_path: Path | str) -> Assembled:
    """Run every stage and return the manifest plus extracted asset files."""
    pdf_path = Path(pdf_path)
    doc = extract.extract_document(pdf_path)
    doc = furniture.strip_furniture(doc)
    items = layout.reading_order(doc)
    blocks = structure.build_blocks(items, doc)
    return assemble.to_manifest(blocks, doc, source_name=pdf_path.stem)
