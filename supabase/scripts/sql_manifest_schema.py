#!/usr/bin/env python3
"""The Codex manifest JSON Schema that save_manifest() checks, and its drift check.

save_manifest() validates manifests with pg_jsonschema against a schema embedded
in SQL (function public.codex_manifest_schema(), between $codex_schema$ quotes).
That schema is the generated one (scripts/gen_types.py, from the Pydantic
models) plus the stricter rules of docs/phase-2/CONTRACTS.md section 2. The
tightening is a fixed transform (tighten() below), so the SQL copy can always
be re-derived and compared.

Usage (repo root):
    python supabase/scripts/sql_manifest_schema.py           # print the tightened schema
    python supabase/scripts/sql_manifest_schema.py --check   # exit 1 if the SQL copy drifted

The generated schema is looked up in $CODEX_SCHEMA_PATH, then
packages/codex-ui/src/types/codex.schema.json, then
reader/src/types/codex.schema.json (first that exists).

When the check fails: run this script, paste its output into a NEW migration
that does CREATE OR REPLACE FUNCTION public.codex_manifest_schema() (same
$codex_schema$ quoting). The check reads the newest migration that defines it.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"
SCHEMA_CANDIDATES = (
    REPO_ROOT / "packages" / "codex-ui" / "src" / "types" / "codex.schema.json",
    REPO_ROOT / "reader" / "src" / "types" / "codex.schema.json",
)

# CONTRACTS.md section 2 (keep in sync with codex_manifest_problem() in SQL).
BLOCK_ID_PATTERN = "^[A-Za-z0-9_-]{1,64}$"
IMAGE_SRC_PATTERN = "^assets/[A-Za-z0-9_-]{1,64}\\.(webp|png|jpg|jpeg)$"
YOUTUBE_ID_PATTERN = "^[A-Za-z0-9_-]{11}$"
MAX_BLOCKS = 20000
MAX_CONTENT_CHARS = 20000
MAX_ALT_CHARS = 500
MAX_WIDGET_TITLE_CHARS = 200

EMBEDDED_RE = re.compile(r"\$codex_schema\$(.*?)\$codex_schema\$", re.S)


def find_generated_schema() -> Path:
    env = os.environ.get("CODEX_SCHEMA_PATH")
    candidates = [Path(env)] if env else list(SCHEMA_CANDIDATES)
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError("generated codex.schema.json not found in: "
                            + ", ".join(str(p) for p in candidates))


def tighten(generated: dict[str, Any]) -> dict[str, Any]:
    """Apply the CONTRACTS section 2 rules to the generated schema.

    Raises KeyError/AssertionError if the generated schema no longer has the
    shape this transform expects, so a model change fails loudly here.
    """
    s = copy.deepcopy(generated)
    block = s["$defs"]["CodexBlock"]
    props = block["properties"]

    # Block ids: required, editor/parser format (parser UUIDs also match).
    props["id"] = {"title": "Id", "type": "string", "pattern": BLOCK_ID_PATTERN}
    if "id" not in block["required"]:
        block["required"] = [*block["required"], "id"]

    assert props["content"]["type"] == "string"
    props["content"]["maxLength"] = MAX_CONTENT_CHARS

    # Images: manifest-relative src only; alt length.
    src_string, src_null = props["src"]["anyOf"]
    assert src_string == {"type": "string"} and src_null == {"type": "null"}
    src_string["pattern"] = IMAGE_SRC_PATTERN
    alt_string = props["alt"]["anyOf"][0]
    assert alt_string["type"] == "string"
    alt_string["maxLength"] = MAX_ALT_CHARS

    # properties.hidden is a boolean on any block.
    props_obj = props["properties"]["anyOf"][0]
    assert props_obj["type"] == "object"
    props_obj["properties"] = {"hidden": {"type": "boolean"}}

    # Widgets: YouTube only, fixed property set, empty content.
    block["allOf"] = [{
        "if": {"properties": {"type": {"const": "widget"}}, "required": ["type"]},
        "then": {
            "required": ["properties"],
            "properties": {
                "content": {"const": ""},
                "properties": {
                    "type": "object",
                    "required": ["kind", "video_id"],
                    "additionalProperties": False,
                    "properties": {
                        "kind": {"const": "youtube"},
                        "video_id": {"type": "string", "pattern": YOUTUBE_ID_PATTERN},
                        "title": {"type": "string", "maxLength": MAX_WIDGET_TITLE_CHARS},
                        "hidden": {"type": "boolean"},
                    },
                },
            },
        },
    }]

    blocks = s["properties"]["blocks"]
    assert blocks["type"] == "array"
    blocks["maxItems"] = MAX_BLOCKS
    return s


def _defining_migrations() -> list[Path]:
    return sorted(p for p in MIGRATIONS_DIR.glob("*.sql")
                  if "FUNCTION public.codex_manifest_schema()" in p.read_text(encoding="utf-8"))


def embedded_schema() -> tuple[Path, dict[str, Any]]:
    """The schema in the newest migration that defines codex_manifest_schema()."""
    migrations = _defining_migrations()
    if not migrations:
        raise FileNotFoundError("no migration defines public.codex_manifest_schema()")
    path = migrations[-1]
    matches = EMBEDDED_RE.findall(path.read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise ValueError(f"{path.name}: expected exactly one $codex_schema$ block, found {len(matches)}")
    return path, json.loads(matches[0])


def expected_schema() -> dict[str, Any]:
    return tighten(json.loads(find_generated_schema().read_text(encoding="utf-8")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="fail if the SQL copy drifted")
    args = parser.parse_args(argv)
    expected = expected_schema()
    if not args.check:
        print(json.dumps(expected, indent=2, ensure_ascii=False))
        return 0
    path, embedded = embedded_schema()
    if embedded != expected:
        print(f"{path.name}: embedded manifest schema is stale. "
              "Run python supabase/scripts/sql_manifest_schema.py and put the output in a new migration.")
        return 1
    print(f"{path.name}: embedded manifest schema is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
