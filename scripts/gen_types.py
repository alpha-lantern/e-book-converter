#!/usr/bin/env python3
"""Generate the shared TypeScript manifest types from the engine's Pydantic models.

The Pydantic models in engine/codex_engine/models.py are the single source of
truth for the Codex manifest format. This script exports their JSON Schema
(serialization mode, i.e. the shape of the JSON the engine writes) and converts
it into TypeScript with a small, dependency-free schema -> TS translator.

Outputs:
    packages/codex-ui/src/types/codex.schema.json   JSON Schema of CodexManifest
    packages/codex-ui/src/types/codex.generated.ts  TypeScript types (+ enum value arrays)

The reader (reader/src/types/codex.ts) and the editor import them via
`@codex/ui/types`.

Usage (from the repo root):
    python scripts/gen_types.py           # (re)write the generated files
    python scripts/gen_types.py --check   # exit 1 if committed files are stale

The translator only supports the JSON Schema subset Pydantic emits for these
models ($ref, anyOf, enum, object/array/primitive types). Anything else raises,
so an unsupported model change fails loudly instead of producing wrong types.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = REPO_ROOT / "engine"
TYPES_DIR = REPO_ROOT / "packages" / "codex-ui" / "src" / "types"
SCHEMA_PATH = TYPES_DIR / "codex.schema.json"
TS_PATH = TYPES_DIR / "codex.generated.ts"

HEADER = (
    "// AUTO-GENERATED — do not edit; run python scripts/gen_types.py\n"
    "// Source of truth: engine/codex_engine/models.py (Pydantic, serialization schema).\n"
)

PRIMITIVES = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "null": "null"}


def build_schema() -> dict[str, Any]:
    sys.path.insert(0, str(ENGINE_DIR))
    from codex_engine.models import CodexManifest  # noqa: PLC0415 (needs sys.path first)

    return CodexManifest.model_json_schema(mode="serialization")


def ref_name(ref: str) -> str:
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise ValueError(f"Unsupported $ref: {ref}")
    return ref[len(prefix):]


def to_const_name(type_name: str) -> str:
    """CodexBlockType -> CODEX_BLOCK_TYPES"""
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", type_name).upper()
    return snake + "S"


def ts_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return ref_name(schema["$ref"])
    if "anyOf" in schema:
        parts: list[str] = []
        for sub in schema["anyOf"]:
            t = ts_type(sub)
            if t not in parts:
                parts.append(t)
        return " | ".join(parts)
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    if "enum" in schema:
        return " | ".join(json.dumps(v, ensure_ascii=False) for v in schema["enum"])

    kind = schema.get("type")
    if kind in PRIMITIVES:
        return PRIMITIVES[kind]
    if kind == "array":
        item = ts_type(schema.get("items", {})) if schema.get("items") else "unknown"
        return f"Array<{item}>"
    if kind == "object":
        if "properties" in schema:
            raise ValueError("Inline object schemas with properties are not supported; use a model")
        extra = schema.get("additionalProperties", True)
        value = "unknown" if extra in (True, {}) else ts_type(extra)
        return f"Record<string, {value}>"
    if not schema:
        return "unknown"
    raise ValueError(f"Unsupported schema fragment: {json.dumps(schema, sort_keys=True)}")


def jsdoc(text: str | None, indent: str = "") -> list[str]:
    if not text:
        return []
    lines = text.strip().splitlines()
    if len(lines) == 1:
        return [f"{indent}/** {lines[0]} */"]
    return [f"{indent}/**"] + [f"{indent} * {line}".rstrip() for line in lines] + [f"{indent} */"]


def render_definition(name: str, schema: dict[str, Any]) -> list[str]:
    out = jsdoc(schema.get("description"))
    if "enum" in schema:
        const = to_const_name(name)
        values = ", ".join(json.dumps(v, ensure_ascii=False) for v in schema["enum"])
        out.append(f"export const {const} = [{values}] as const;")
        out.append(f"export type {name} = (typeof {const})[number];")
        return out
    if schema.get("type") != "object" or "properties" not in schema:
        out.append(f"export type {name} = {ts_type(schema)};")
        return out

    required = set(schema.get("required", []))
    out.append(f"export interface {name} {{")
    for prop, prop_schema in schema["properties"].items():
        out.extend(jsdoc(prop_schema.get("description"), indent="  "))
        optional = "" if prop in required else "?"
        out.append(f"  {prop}{optional}: {ts_type(prop_schema)};")
    out.append("}")
    return out


def render_ts(schema: dict[str, Any]) -> str:
    defs = schema.get("$defs", {})
    blocks: list[list[str]] = [render_definition(name, defs[name]) for name in sorted(defs)]
    root = {k: v for k, v in schema.items() if k != "$defs"}
    blocks.append(render_definition(schema["title"], root))
    body = "\n\n".join("\n".join(lines) for lines in blocks)
    return f"{HEADER}\n{body}\n"


def render_schema(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if generated files are out of date")
    args = parser.parse_args()

    schema = build_schema()
    outputs = {SCHEMA_PATH: render_schema(schema), TS_PATH: render_ts(schema)}

    if args.check:
        stale = []
        for path, expected in outputs.items():
            actual = path.read_text(encoding="utf-8") if path.exists() else ""
            if actual != expected:
                stale.append(path)
                rel = str(path.relative_to(REPO_ROOT))
                diff = difflib.unified_diff(
                    actual.splitlines(keepends=True), expected.splitlines(keepends=True),
                    fromfile=f"{rel} (committed)", tofile=f"{rel} (expected)",
                )
                sys.stderr.writelines(list(diff)[:60])
        if stale:
            names = ", ".join(str(p.relative_to(REPO_ROOT)) for p in stale)
            print(
                f"ERROR: generated manifest types are out of date: {names}\n"
                "The Pydantic models changed without regenerating. Run `python scripts/gen_types.py` "
                "and commit the result.",
                file=sys.stderr,
            )
            return 1
        print("Generated manifest types are up to date.")
        return 0

    TYPES_DIR.mkdir(parents=True, exist_ok=True)
    for path, content in outputs.items():
        with path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        print(f"wrote {path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
