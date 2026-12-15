"""
v2 conversion pipeline: PDF -> CodexManifest in explicit, separately tested stages.

    extract.extract_document(pdf_path)          -> ir.Document
    furniture.strip_furniture(doc)              -> ir.Document   (headers/footers/page numbers removed)
    layout.reading_order(doc)                   -> list[ir.ReadingItem]
    structure.build_blocks(items, doc)          -> list[ir.StructBlock]
    [enhance.enhance_blocks(blocks, doc, ...)   -> EnhanceResult  OPTIONAL, off unless an enhancer is passed]
    assemble.to_manifest(blocks, doc, name)     -> assemble.Assembled(manifest, assets)

Every stage function keeps the signature above; see ir.py for the data contract.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Optional

from . import assemble, extract, furniture, layout, structure
from .assemble import Assembled
from .enhance import Enhancer

__all__ = ["run", "Assembled", "Enhancer"]


def run(pdf_path: Path | str, enhancer: Optional[Enhancer] = None) -> Assembled:
    """Run every stage and return the manifest plus extracted asset files.

    ``enhancer`` (default None) enables the optional AI enhancer stage between structure and
    assemble. With None nothing is sent anywhere. The enhancer never makes conversion fail:
    its problems become ``doc.warnings`` and the rule-based blocks are kept. Its usage report
    is on ``enhancer.last_result``.
    """
    pdf_path = Path(pdf_path)
    doc = extract.extract_document(pdf_path)
    doc = furniture.strip_furniture(doc)
    items = layout.reading_order(doc)
    blocks = structure.build_blocks(items, doc)
    if enhancer is not None:
        try:
            result = enhancer(blocks, doc)
            blocks = result.blocks
            if result.warnings:
                doc = replace(doc, warnings=doc.warnings + tuple(result.warnings))
        except Exception as exc:  # noqa: BLE001 - defence in depth; enhance_blocks should not raise
            doc = replace(doc, warnings=doc.warnings + (
                f"enhance_failed: {type(exc).__name__}: {str(exc)[:200]}; kept rule-based blocks",))
    return assemble.to_manifest(blocks, doc, source_name=pdf_path.stem)
