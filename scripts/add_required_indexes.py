#!/usr/bin/env python3
"""Idempotently add @@index([col]) for required hot/UI-exposed columns in
prisma/schema.prisma.

Required columns: the hardcoded hot columns (creator_id, assignee_id,
organization_id), every FK column auto-detected from
`@relation(..., fields: [col], ...)` declarations on the model, and every
column exposed for filtering/sorting in generated UI (a generated list
view's `x-display.table`, or `x-filter-values`) per Issue #726, and every
labelField column another entity's list or many-to-many picker reads through
a relation (Issue #900) — mirrors code_generator/validate.py's index
requirement.
Run from the repo root: `python3 scripts/add_required_indexes.py`.

Re-running is a no-op if all required indexes are already present.
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code_generator"))
import yaml  # noqa: E402
from build_user_schema import build_user_schema  # noqa: E402
from validate import derive_fk_label_index_columns, derive_ui_exposed_index_columns  # noqa: E402

REQUIRED_COLUMNS = ("creator_id", "assignee_id", "organization_id")
SCHEMA_PATH = Path("prisma/schema.prisma")
USER_SCHEMA_PATH = Path("code_generator/json_schema.yaml")

_RELATION_DECL = re.compile(r"@relation\(([^)]*)\)")
_RELATION_FIELDS_ARG = re.compile(r"fields:\s*\[\s*([^\]]+)\]")
_UNIQUE_SCALAR = re.compile(r"^\s*(\w+)\s+\S.*?@unique\b", re.MULTILINE)


def find_model_blocks(text: str) -> list[tuple[int, int, str]]:
    """Return [(start, end, block_text)] for each top-level `model X { ... }`."""
    out: list[tuple[int, int, str]] = []
    i = 0
    pattern = re.compile(r"^model\s+(\w+)\s*\{", re.MULTILINE)
    for m in pattern.finditer(text):
        # Find matching closing brace, accounting for nested braces (rare in Prisma).
        depth = 1
        j = m.end()
        while j < len(text) and depth > 0:
            ch = text[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        if depth != 0:
            raise RuntimeError(f"Unbalanced braces starting at {m.start()}")
        out.append((m.start(), j, text[m.start():j]))
        i = j
    return out


def existing_indexed_columns(block: str) -> set[str]:
    """Columns that count as already indexed: LEFTMOST column of some
    @@index([...]), or a column carrying an inline @unique attribute (Prisma/
    Postgres creates an implicit unique index for those — e.g. the parent-side
    FK of a bridge model).

    Matches the rule enforced by code_generator/validate.py — only the leading
    column of a composite index is usable for single-column lookups in
    Postgres, so trailing positions don't count as 'indexed' here.
    """
    cols: set[str] = set()
    for decl in re.findall(r"@@index\(\s*\[([^\]]+)\]", block):
        first = decl.split(",", 1)[0].strip()
        if first:
            cols.add(first)
    cols |= set(_UNIQUE_SCALAR.findall(block))
    return cols


def relation_fk_columns(block: str) -> set[str]:
    """FK columns declared via `@relation(..., fields: [col, ...], ...)`.

    Mirrors code_generator/validate.py's auto-detection so this script adds
    indexes for exactly the columns validate.py checks, not just the
    hardcoded REQUIRED_COLUMNS.
    """
    cols: set[str] = set()
    for decl in _RELATION_DECL.findall(block):
        m = _RELATION_FIELDS_ARG.search(decl)
        if m:
            first = m.group(1).split(",", 1)[0].strip()
            if first:
                cols.add(first)
    return cols


def has_column(block: str, col: str) -> bool:
    # Match `<col>` followed by whitespace and a type — i.e. the field declaration line.
    return bool(re.search(rf"^\s*{re.escape(col)}\s+\S", block, re.MULTILINE))


def patch_block(block: str, ui_cols: set[str]) -> tuple[str, list[str]]:
    """Insert missing @@index([col]) lines just before the closing `}`."""
    indexed = existing_indexed_columns(block)
    required = set(REQUIRED_COLUMNS) | relation_fk_columns(block) | ui_cols
    additions: list[str] = []
    for col in sorted(required):
        if has_column(block, col) and col not in indexed:
            additions.append(f"  @@index([{col}])")
    if not additions:
        return block, []

    # Find the last `}` and insert before it, preserving any prior trailing newline.
    close_idx = block.rfind("}")
    head = block[:close_idx].rstrip("\n")
    tail = block[close_idx:]
    new_block = head + "\n" + "\n".join(additions) + "\n" + tail
    return new_block, additions


def derive_ui_columns() -> dict[str, set[str]]:
    """Build the EXPANDED intermediate schema (mirrors `npm run generate-code`'s
    own `build_user_schema.py` step) into a scratch temp file and derive
    UI-exposed (Issue #726) and relation-label (Issue #900) index columns
    from it.

    Must use the expanded form, not `code_generator/json_schema.yaml` (the
    hand-authored source) directly: the hand-authored form declares a
    many-to-one relationship as a bare property (e.g. `role: {$ref: ...}`),
    which `derive_ui_exposed_index_columns()` would misidentify as a plain
    scalar column — see that function's docstring.
    """
    if not USER_SCHEMA_PATH.exists() or not SCHEMA_PATH.exists():
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "intermediate.yaml"
        build_user_schema(USER_SCHEMA_PATH, SCHEMA_PATH, out_path)
        with out_path.open() as f:
            expanded_schema = yaml.safe_load(f)
    derived = derive_ui_exposed_index_columns(expanded_schema)
    for model, cols in derive_fk_label_index_columns(expanded_schema).items():
        derived.setdefault(model, set()).update(cols)
    return derived


def main() -> int:
    if not SCHEMA_PATH.exists():
        print(f"error: {SCHEMA_PATH} not found (run from repo root)", file=sys.stderr)
        return 2
    text = SCHEMA_PATH.read_text()

    if USER_SCHEMA_PATH.exists():
        ui_derived = derive_ui_columns()
    else:
        ui_derived = {}
        print(
            f"warning: {USER_SCHEMA_PATH} not found — skipping UI-exposed "
            f"(Issue #726) index derivation, only hot/FK columns will be added.",
            file=sys.stderr,
        )

    blocks = find_model_blocks(text)
    # Apply patches from the end to keep earlier offsets valid.
    out = text
    total_added = 0
    summary: list[str] = []
    for start, end, block in reversed(blocks):
        model_name = re.match(r"model\s+(\w+)", block).group(1)
        new_block, additions = patch_block(block, ui_derived.get(model_name, set()))
        if additions:
            out = out[:start] + new_block + out[end:]
            total_added += len(additions)
            for a in additions:
                summary.append(f"  {model_name}: {a.strip()}")

    if total_added == 0:
        print("schema.prisma already has all required indexes; no changes.")
        return 0

    SCHEMA_PATH.write_text(out)
    print(f"Added {total_added} index declaration(s):")
    for line in summary:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
