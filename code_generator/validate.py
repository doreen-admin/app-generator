"""
validate.py — Schema and generated-output validation.

Most checks here are called by generate() before any files are written, and
collect all problems so they can be reported together rather than one at a
time. One exception: validate_write_once_stub_asymmetry() must run at the
END of generate(), once this run's write-once stubs are on disk and its
manifest's stub history reflects them — see that function's docstring.

Raises SchemaValidationError (a ValueError subclass) on failure so generate()
can catch it and print a clean message without a traceback.
"""
import re
from collections import Counter
from pathlib import Path

from build_context import _raw_def, _extract_children_of
from helpers.bridge_direction import bridge_child_property
from helpers.label_field import resolve_label_paths
from helpers.naming import to_pascal_case
from helpers.schema_helpers import (
    get_parent_relationships, get_internal_bridge_fk_prop_names,
    get_entity_properties, get_entity_required, get_self_only_flags,
    get_direct_attachment_fk_props, schema_has_direct_attachment_fk,
    is_write_only_prop, _get_actual_type, resolve_set_fields, resolve_parent_fk_props,
    is_text_column_prop,
)
from helpers.state_machine_parser import ParseError, parse_state_machine_diagram
from keys import x_approval as approval_key
from manifest import sha256_file
from payment_config import PAYMENT_PRICE_ID_FIELD, resolve_payment_price_source
from schema_deriver import parse_prisma_schema
from version_of import version_of_errors, validate_version_of_prisma as _validate_version_of_prisma

_SNAKE_CASE = re.compile(r'^(__)?[a-z][a-z0-9_]*$')
_ID_SUFFIX  = re.compile(r'_id$')

# nativeEnum (Prisma `enum` block) member naming convention -- lowercase
# snake_case, matching the established majority (16/20 nativeEnum types,
# 61/80 members, plus every x-approval.set_fields reference-side literal,
# per the cmd_493 inventory in docs/knowledge/enum-member-naming.md).
# PascalCase members (e.g. legacy ApprovalRequestStatus.Pending) are no
# longer permitted for newly-defined or newly-added enum members.
_ENUM_MEMBER_NAME = re.compile(r'^[a-z][a-z0-9_]*$')

# Columns that MUST be indexed (leftmost column of some @@index) when present
# on a model.  See docs/knowledge/prisma-schema-conventions.md.
_REQUIRED_INDEX_COLUMNS = ('creator_id', 'assignee_id', 'organization_id')


class SchemaValidationError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Prisma schema validation (separate from the YAML validation below)
# ---------------------------------------------------------------------------

_MODEL_HEAD = re.compile(r'^model\s+(\w+)\s*\{', re.MULTILINE)
_INDEX_DECL = re.compile(r'@@index\(\s*\[([^\]]+)\]')
_RELATION_DECL = re.compile(r'@relation\(([^)]*)\)')
_RELATION_FIELDS_ARG = re.compile(r'fields:\s*\[\s*([^\]]+)\]')
_UNIQUE_SCALAR = re.compile(r'^\s*(\w+)\s+\S.*?@unique\b', re.MULTILINE)


def _iter_model_blocks(text: str):
    """Yield (model_name, body_text) for each top-level `model X { ... }` block."""
    for m in _MODEL_HEAD.finditer(text):
        depth = 1
        j = m.end()
        while j < len(text) and depth > 0:
            ch = text[j]
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
            j += 1
        if depth != 0:
            raise SchemaValidationError(
                f"Prisma schema: unbalanced braces starting at offset {m.start()}"
            )
        # body = text between the opening '{' and the matching '}'
        yield m.group(1), text[m.end():j - 1]


def _model_has_column(body: str, col: str) -> bool:
    # Match `<col>` followed by whitespace and a type — i.e. a field declaration.
    return bool(re.search(rf'^\s*{re.escape(col)}\s+\S', body, re.MULTILINE))


def _leftmost_indexed_columns(body: str) -> set[str]:
    """Set of columns that appear as the LEFTMOST column in some @@index([...])."""
    out: set[str] = set()
    for decl in _INDEX_DECL.findall(body):
        first = decl.split(',', 1)[0].strip()
        if first:
            out.add(first)
    return out


def _relation_fk_columns(body: str) -> set[str]:
    """FK columns declared via `@relation(..., fields: [col, ...], ...)`.

    Auto-detects every FK on the model — not just the hardcoded hot columns in
    `_REQUIRED_INDEX_COLUMNS` — so bridge/relation columns added later (e.g.
    `commentable_id`, `approval_flow_id`) are checked without needing a manual
    list update.  Only the leftmost field of a composite FK is returned,
    matching the single-column-filtering convention used by
    `_leftmost_indexed_columns`.
    """
    cols: set[str] = set()
    for decl in _RELATION_DECL.findall(body):
        m = _RELATION_FIELDS_ARG.search(decl)
        if m:
            first = m.group(1).split(',', 1)[0].strip()
            if first:
                cols.add(first)
    return cols


def _unique_scalar_columns(body: str) -> set[str]:
    """Columns with an inline `@unique` field attribute.

    Prisma/Postgres creates an implicit unique index for these (e.g. the
    parent-side FK of a bridge model, which carries `@unique` instead of
    `@@index`), so they count as indexed even without an explicit
    `@@index([...])` declaration.
    """
    return set(_UNIQUE_SCALAR.findall(body))


def _x_display_table_items(entry: dict) -> list:
    """Normalize an entity's `x-display.table` declaration to a list of
    single-key dicts (or [] if absent). Mirrors context.py's own parsing:
    `x-display` may be a bare list (older shorthand) or a dict with a
    `table` key."""
    xdisplay = entry.get('x-display')
    if isinstance(xdisplay, list):
        return xdisplay
    if isinstance(xdisplay, dict) and isinstance(xdisplay.get('table'), list):
        return xdisplay['table']
    return []


def _index_exempt_column(prop_def: dict) -> bool:
    """Issue #726: enum and boolean columns are excluded from
    derive_ui_exposed_index_columns()'s required-index set, so
    validate_prisma_indexes() does not fail a model for lacking one. This is
    a demo-simplicity decision, not a claim that these columns never benefit
    from an index — load-test measurement (cmd_1192, subtask_1192c) found
    that actual selectivity of the filtered value, not the column's type,
    determines whether an index helps, and that an enum or boolean column
    can still see a substantial win (e.g. filtering a minority value). A
    consumer that wants one anyway (e.g. as the leftmost column of a
    composite index) may still declare it; this only relaxes the
    requirement, it does not forbid the column from being indexed."""
    return bool(prop_def.get('_prisma_native_enum_type')) or _get_actual_type(prop_def) == 'boolean'


def field_always_has_value(field_name: str, field_props: dict, req_set: set) -> bool:
    """True when every stored row holds a value for this column (Issue #1463).

    "Required" (in the entity's ``required`` list) is about *input*: the create
    form and API must supply the field. "Non-nullable" is about the *database*:
    the column is never null. A NOT NULL column with a Prisma ``@default(...)``
    is non-nullable but not required, because the default supplies the value.
    Checks that need "always has a value" (list primary field, labelField
    paths, the x-payment Price) use this function, not ``required`` alone.

    - ``type: [..., 'null']`` or ``nullable: true`` (nullable in Prisma): False.
    - Listed in ``required``: True.
    - A ``default:`` (static Prisma default or a json-schema one): True.
    - ``_prisma_dynamic_default`` (NOT NULL with ``now()`` / ``cuid()`` /
      ``uuid()`` / ``autoincrement()``, set by schema_deriver.py): True.
    - Otherwise False: a column outside ``required`` with no default may be
      left out on create, so it is treated as optional.
    """
    fdef = field_props.get(field_name) or {}
    t = fdef.get('type')
    if (isinstance(t, list) and 'null' in t) or fdef.get('nullable') is True:
        return False
    if field_name in req_set:
        return True
    return 'default' in fdef or bool(fdef.get('_prisma_dynamic_default'))


def derive_ui_exposed_index_columns(schema: dict) -> dict[str, set[str]]:
    """Per-Prisma-model set of scalar columns exposed for filtering/sorting
    in generated UI — Issue #726's decided indexing policy: a column gets an
    automatic index when it appears in a generated list view
    (`x-display.table`), or is referenced by `x-filter-values`, UNLESS the
    column is enum- or boolean-typed (see `_index_exempt_column()`).

    Expects the EXPANDED intermediate schema (`code_generator/.generated/
    json_schema.yaml`, the same input generate.py itself consumes) — not the
    hand-authored `code_generator/json_schema.yaml` source. The hand-authored
    form declares a many-to-one relationship as a bare property (e.g.
    `role: {$ref: '#/definitions/role'}`); build_user_schema.py expands that
    into the real FK scalar column (`role_id`, carrying `x-relationship`)
    that this function's relation exclusion below depends on. Feeding the
    hand-authored form here would misidentify every such relation-display
    column (`role`, `organization`, ...) as a plain scalar column, and a
    consumer that then wrote `@@index([role])` would target a Prisma
    relation FIELD rather than its scalar FK column — not a valid index.

    Excludes relationship display columns: an `x-display.table` entry naming
    a relation (e.g. `resource`, backed by the real column `resource_id`)
    rather than a scalar property is skipped here — the FK column itself is
    already covered by `_relation_fk_columns()`/`_REQUIRED_INDEX_COLUMNS`.
    Also excludes virtual columns with no backing DB column at all (neither
    a scalar property nor a `{name}_id` relation) — there is nothing to
    index.

    Every raw (`__x`) and view (`x`) definition is scanned independently —
    `x-display` is normally declared on the raw entity, `x-filter-values`
    only ever on a view (see build_context.py) — and each definition key is
    resolved to its backing Prisma model via `_resolve_backing_model_name()`,
    so a column declared through a proxy view (e.g. `setting` -> `user`)
    attributes its index requirement to the real model.
    """
    defs = schema.get('definitions', {}) or {}
    out: dict[str, set[str]] = {}

    for def_key, entry in defs.items():
        if not isinstance(entry, dict):
            continue

        table = _x_display_table_items(entry)
        filter_values = entry.get('x-filter-values') or {}
        if not table and not filter_values:
            continue

        props = get_entity_properties(def_key, schema)
        model_name = _resolve_backing_model_name(def_key, defs)
        candidates = out.setdefault(model_name, set())

        for item in table:
            if not isinstance(item, dict) or not item:
                continue
            field_name = next(iter(item))
            is_scalar_prop = field_name in props
            is_relation = f'{field_name}_id' in props
            if is_scalar_prop and not is_relation and not _index_exempt_column(props[field_name]):
                candidates.add(field_name)

        for field_name in filter_values:
            prop_def = props.get(field_name)
            if prop_def is not None and _index_exempt_column(prop_def):
                continue
            candidates.add(field_name)

    return {model: cols for model, cols in out.items() if cols}


def _simple_label_column(label_field) -> str | None:
    """The single target column a labelField names, or None for a dotted
    (`approver_role.name`) or composite (`[a, b]`) labelField. Both are
    sortable and filterable (Issue #1459, #1464;
    build_context._relation_label_parts), but their columns are not required
    to have an index here (decided for Issue #1464): a text part is a
    substring match no B-tree index serves, a dotted part sits on a model two
    or more joins away, and the list query's statement timeout bounds the
    scan."""
    if isinstance(label_field, str) and label_field and '.' not in label_field:
        return label_field
    return None


def derive_fk_label_index_columns(schema: dict) -> dict[str, set[str]]:
    """Issue #900 (design Rule 2): per-Prisma-model set of label columns that
    another entity's list view or picker reads through a relation, so the
    TARGET column needs an index of its own.

    A relation's target labelField column is required when
      * an entity's `x-display.table` shows a many-to-one or one-to-one
        (selector) relation column (`resource`, backed by `resource_id`) --
        the list filters and sorts it by the related row's label
        (RELATION_FILTER_FIELDS in getters.ts); or
      * an entity declares a many-to-many relation (`x-relationships`) whose
        array property is drawn as a picker (`x-outputType: list`) -- no
        filter reads it yet, but indexing ahead of one costs nothing.
    Only a simple labelField counts (see `_simple_label_column`); a missing
    labelField means `name`, as everywhere else. The column is skipped when it
    is the primary key (`id`), or enum- or boolean-typed on the target (the
    Issue #726 exemption, `_index_exempt_column`). Columns the target model
    does not have (a virtual label) are dropped by validate_prisma_indexes(),
    which only checks columns the model declares.

    Like derive_ui_exposed_index_columns(), this needs the EXPANDED
    intermediate schema, where a many-to-one relation is the FK column
    (`role_id`) carrying `x-relationship`.
    """
    defs = schema.get('definitions', {}) or {}
    out: dict[str, set[str]] = {}

    def _require(target: str, label_field) -> None:
        column = _simple_label_column(label_field)
        if not column or column == 'id' or target not in defs:
            return
        prop_def = get_entity_properties(target, schema).get(column)
        if prop_def is not None and _index_exempt_column(prop_def):
            return
        out.setdefault(_resolve_backing_model_name(target, defs), set()).add(column)

    for def_key, entry in defs.items():
        if not isinstance(entry, dict):
            continue
        props = get_entity_properties(def_key, schema)

        for item in _x_display_table_items(entry):
            if not isinstance(item, dict) or not item:
                continue
            field_name = next(iter(item))
            fk_def = props.get(f'{field_name}_id')
            rel = (fk_def or {}).get('x-relationship') if isinstance(fk_def, dict) else None
            if not isinstance(rel, dict) or rel.get('type') not in ('many-to-one', 'one-to-one'):
                continue
            if rel.get('target'):
                _require(rel['target'], rel.get('labelField', 'name'))

        for rel_name, rel in (entry.get('x-relationships') or {}).items():
            if not isinstance(rel, dict) or rel.get('type') != 'many-to-many' or not rel.get('target'):
                continue
            array_def = props.get(rel_name)
            if isinstance(array_def, dict) and array_def.get('x-outputType') == 'list':
                _require(rel['target'], rel.get('labelField', 'name'))

    return {model: cols for model, cols in out.items() if cols}


def _autocomplete_context_field_in_form_state(prop_def: dict) -> bool:
    """True when the generated FormUpsert keeps this field's current value in
    React state, so x-autocomplete-context can name it. Text, number, decimal
    and uri controls are uncontrolled inputs read through a ref; naming one
    emits a reference to a variable the form never declares. Mirrors the
    categories in build_context._categorize_form_fields."""
    rel = prop_def.get('x-relationship')
    if rel:
        return rel.get('type') in ('many-to-one', 'one-to-one')
    xc = prop_def.get('x-custom-component')
    if isinstance(xc, dict) and isinstance(xc.get('target'), list) and 'upsert' in xc['target']:
        return True
    actual = _get_actual_type(prop_def)
    if actual == 'boolean':
        return True
    if actual == 'string' and prop_def.get('format') in ('date', 'date-time', 'time'):
        return True
    if actual == 'string' and prop_def.get('format') == 'uri':
        return False
    if actual == 'string' and prop_def.get('x-entity-select'):
        return True
    return isinstance(prop_def.get('enum'), list)


def validate_prisma_indexes(schema_path: str | Path, schema: dict | None = None) -> None:
    """Verify every model has @@index for required hot columns.

    A column counts as indexed when it appears as the leftmost column of some
    @@index([...]) declaration on the same model — that's what the Postgres
    planner can use for filtering on that single column.

    `schema` (the parsed, EXPANDED intermediate schema — see
    `derive_ui_exposed_index_columns()`'s docstring) is optional so this
    stays callable against a bare `.prisma` file with no JSON-schema context
    (as the existing unit tests do). When given, it additionally enforces
    Issue #726's UI-exposed indexing policy. Every real caller in this
    codebase (generate.py, validate_schema_cli.py) has the expanded schema in
    hand and passes it, so this half of the check is fail-closed in
    practice, not opt-in.

    Raises SchemaValidationError listing every missing index so the author
    fixes them in one pass.
    """
    path = Path(schema_path)
    if not path.exists():
        raise SchemaValidationError(
            f"Prisma schema not found at {path} — required for index validation."
        )
    text = path.read_text()

    ui_derived = derive_ui_exposed_index_columns(schema) if schema is not None else {}
    label_derived = derive_fk_label_index_columns(schema) if schema is not None else {}

    errors: list[str] = []
    for name, body in _iter_model_blocks(text):
        indexed = _leftmost_indexed_columns(body) | _unique_scalar_columns(body)
        hot_cols = set(_REQUIRED_INDEX_COLUMNS) | _relation_fk_columns(body)
        for col in sorted(hot_cols):
            if _model_has_column(body, col) and col not in indexed:
                errors.append(
                    f"model '{name}': missing required @@index([{col}]).  "
                    f"Postgres does not auto-index this column; queries that filter "
                    f"on it (FK/bridge lookups, Creator/Assignee scoping, org "
                    f"filtering) will fall back to a full table scan.  Run "
                    f"`python3 scripts/add_required_indexes.py` to add it, or write "
                    f"`@@index([{col}])` (or a composite starting with this column) "
                    f"by hand."
                )
        for col in sorted(ui_derived.get(name, set()) - hot_cols):
            if _model_has_column(body, col) and col not in indexed:
                errors.append(
                    f"model '{name}': missing required @@index([{col}]).  "
                    f"'{col}' is exposed for filtering/sorting in a generated list "
                    f"view (x-display.table) or x-filter-values (Issue #726); "
                    f"without an index, that query falls back to a full table scan "
                    f"as the dataset grows.  Run `python3 scripts/"
                    f"add_required_indexes.py` to add it, or write "
                    f"`@@index([{col}])` (or a composite starting with this column) "
                    f"by hand."
                )
        for col in sorted(label_derived.get(name, set()) - hot_cols - ui_derived.get(name, set())):
            if _model_has_column(body, col) and col not in indexed:
                errors.append(
                    f"model '{name}': missing required @@index([{col}]).  "
                    f"'{col}' is the labelField another entity's list filters and "
                    f"sorts a relation column by, or its many-to-many picker shows "
                    f"(Issue #900); without an index, that query scans '{name}' in "
                    f"full.  Run `python3 scripts/add_required_indexes.py` to add it, "
                    f"or write `@@index([{col}])` (or a composite starting with this "
                    f"column) by hand."
                )

    if errors:
        bullet_list = '\n'.join(f"  • {e}" for e in errors)
        raise SchemaValidationError(
            f"Prisma index validation failed — {len(errors)} model(s) missing "
            f"required indexes:\n\n{bullet_list}\n"
        )


def _resolve_backing_model_name(def_key: str, defs: dict, _seen: frozenset = frozenset()) -> str:
    """Resolve the Prisma model name that actually backs `def_key`.

    Usually the entity name IS the model name (`role` -> `role`, `__role` ->
    `role`). But a pass-through proxy view like `setting` has no Prisma model
    of its own — its `allOf` $ref chain (`setting` -> `user` -> `__user`)
    ultimately lands on a *different* model (`user`). Stripping the `__`
    prefix from `def_key` alone (the old logic) would look for a
    nonexistent `setting` model in schema.prisma and false-positive an
    error. Walking the chain, same as generate_types.py's
    `_resolve_raw_key`, finds the real backing model instead.
    """
    if def_key in _seen:
        return def_key[2:] if def_key.startswith('__') else def_key
    defn = defs.get(def_key) or {}
    for item in defn.get('allOf', []):
        ref = item.get('$ref')
        if ref:
            return _resolve_backing_model_name(ref.split('/')[-1], defs, _seen | {def_key})
    return def_key[2:] if def_key.startswith('__') else def_key


def validate_self_only_creator_id_columns(schema: dict, prisma_schema_path: str | Path) -> None:
    """Verify every x-self-only entity's underlying Prisma model actually has
    a creator_id column to filter on.

    This can't be checked from the JSON schema alone (like the rest of
    validate_schema() below): creator_id is boilerplate added directly to
    schema.prisma for every generated model and is never listed under a
    definition's 'properties' (see derive_raw_entity in schema_deriver.py) —
    so, like validate_prisma_indexes() above, this reads the real Prisma
    schema text rather than get_entity_properties().
    """
    path = Path(prisma_schema_path)
    if not path.exists():
        raise SchemaValidationError(
            f"Prisma schema not found at {path} — required for x-self-only validation."
        )
    text = path.read_text()
    model_bodies = dict(_iter_model_blocks(text))
    defs = schema.get('definitions') or {}

    errors: list[str] = []
    for def_key, defn in defs.items():
        if not isinstance(defn, dict) or not _SNAKE_CASE.match(def_key):
            continue
        is_self_only, _ = get_self_only_flags(defn)
        if not is_self_only:
            continue
        model_name = _resolve_backing_model_name(def_key, defs)
        body = model_bodies.get(model_name)
        if body is None or not _model_has_column(body, 'creator_id'):
            errors.append(
                f"Definition '{def_key}': x-self-only requires the underlying "
                f"Prisma model '{model_name}' to have a creator_id column to "
                f"filter on, but none was found in schema.prisma."
            )

    if errors:
        bullet_list = '\n'.join(f"  • {e}" for e in errors)
        raise SchemaValidationError(
            f"x-self-only validation failed — {len(errors)} entity(ies) missing "
            f"a creator_id column:\n\n{bullet_list}\n"
        )


def validate_version_of_prisma(schema: dict, prisma_schema_path: str | Path) -> None:
    """Prisma-side prerequisites of `x-version-of` (see version_of.py)."""
    _validate_version_of_prisma(schema, prisma_schema_path, SchemaValidationError)


_UPLOADER_ID = re.compile(r'^\s*uploader_id\s+String\?', re.MULTILINE)
_UPLOADER_ORGANIZATION_ID = re.compile(r'^\s*uploader_organization_id\s+String\?', re.MULTILINE)


def validate_attachment_provenance_columns(prisma_schema_path: str | Path) -> None:
    """Verify that prisma/schema.prisma's `attachment` model records who uploaded a file.

    POST /api/upload creates the `attachment` row as soon as the file is stored and records the
    uploader (`uploader_id`) and the uploader's organization (`uploader_organization_id`). Reading
    an attachment that no record references yet, and attaching an upload to a record, are both
    decided from that provenance, so the generated code cannot work without the two columns.
    Checked here, at generate time, with an actionable message instead of a type error or a
    database error deep inside the generated code. A schema without an `attachment` model at all is
    not asked to add one.
    """
    path = Path(prisma_schema_path)
    if not path.exists():
        return
    body = dict(_iter_model_blocks(path.read_text())).get('attachment')
    if body is None:
        return
    if _UPLOADER_ID.search(body) and _UPLOADER_ORGANIZATION_ID.search(body):
        return
    raise SchemaValidationError(
        "Attachment provenance validation failed — prisma/schema.prisma's `attachment` model must "
        "record who uploaded each file. Add to the `attachment` model:\n\n"
        "  uploader_id              String?\n"
        "  uploader                 user?   @relation(\"AttachmentUploader\", fields: [uploader_id], "
        "references: [id], onDelete: SetNull)\n"
        "  uploader_organization_id String?\n"
        "  @@index([uploader_id])\n\n"
        "and to the `user` model:\n\n"
        "  uploaded_attachments attachment[] @relation(\"AttachmentUploader\")\n\n"
        "See docs/knowledge/attachment-storage.md."
    )


_ATTACHABLE_ID_NULLABLE = re.compile(r'^\s*attachable_id\s+String\?\s*$', re.MULTILINE)


def validate_direct_attachment_prerequisite(schema: dict, prisma_schema_path: str | Path) -> None:
    """Verify the Prisma-schema prerequisite for `x-relationship: {target:
    attachment, type: direct}` is met before generate() writes any code that
    depends on it.

    `docs/knowledge/schema-yaml-configuration.md` ("Direct Attachment FK")
    documents `attachment.attachable_id` as needing to be nullable
    (`onDelete: SetNull`) once ANY entity adopts this feature — a hand-applied
    prisma/schema.prisma edit, like every other x-relationship convention on
    that page, not something the generator writes itself (subtask_788b:
    lib/attachment/direct_actions.ts is now only emitted when this condition
    is true, so this check and that gate agree on the same trigger). Only
    checked when the schema actually uses the feature — a consumer that
    doesn't is never asked to touch prisma/schema.prisma's built-in
    `attachment` model. Without this, a consumer adopting the feature without
    having applied the prerequisite found out only via a `tsc` TS2322 deep
    inside the generated `lib/attachment/direct_actions.ts` (subtask_788b's
    own root cause) — this catches it here, at generate time, with an
    actionable message instead.
    """
    if not schema_has_direct_attachment_fk(schema):
        return

    path = Path(prisma_schema_path)
    if not path.exists():
        raise SchemaValidationError(
            f"Prisma schema not found at {path} — required for direct-attachment "
            f"FK validation."
        )
    model_bodies = dict(_iter_model_blocks(path.read_text()))
    body = model_bodies.get('attachment')
    if body is None or not _ATTACHABLE_ID_NULLABLE.search(body):
        raise SchemaValidationError(
            "Direct-attachment FK validation failed — an entity declares "
            "`x-relationship: {target: attachment, type: direct}`, but "
            "prisma/schema.prisma's `attachment` model does not have a "
            "nullable `attachable_id`. A direct-attachment FK creates an "
            "attachment row with no bridge owner, so attachable_id must be "
            "nullable. Add to the `attachment` model:\n\n"
            "  attachable_id String?\n"
            "  attachable    attachable? @relation(fields: [attachable_id], "
            "references: [id], onDelete: SetNull)\n\n"
            "See docs/knowledge/schema-yaml-configuration.md \"Direct "
            "Attachment FK\"."
        )


def validate_direct_attachment_reverse_fields(schema: dict, prisma_schema_path: str | Path) -> None:
    """Verify that every `x-relationship: {target: attachment, type: direct}`
    declaration has a matching hand-written back-reference field on
    prisma/schema.prisma's `attachment` model (cmd_793③).

    A direct-attachment FK is two-sided in Prisma, like any relation: the
    owning entity gets its own `{field}_id` scalar + relation field (already
    covered by ordinary Prisma-alignment expectations for any FK), but
    `attachment` — a single shared internal model every direct-attachment
    declaration across the whole schema points at — also needs a *named*
    back-reference field, one per declaring entity+field, or `prisma
    generate`/`prisma validate` reject the schema outright (a relation must
    be declared on both sides). Nothing before this check ever verified that
    second half exists; `validate_direct_attachment_prerequisite` above only
    checks `attachable_id` nullability, a different (one-time, not
    per-declaration) prerequisite.

    This intentionally does NOT inject the field, following the pattern
    `docs/knowledge/schema-yaml-configuration.md` "Direct Attachment FK"
    already documents for the rest of this feature's Prisma-alignment
    prerequisites: `generate.py` doesn't write to `prisma/schema.prisma`
    except bridge injection (`inject_bridge_into_schema`) — a materially
    different mechanism because a bridge's own model is entirely
    generator-owned, whereas `attachment` is a hand-maintained shared model
    a consumer may have customized in ways an automatic append could
    conflict with. Fail-closed with an actionable message instead, matching
    every other direct-attachment Prisma-alignment check on this page.

    Naming convention (see docs/knowledge/schema-yaml-configuration.md):
    field `{entity}_{relation_name}`, type `{entity}?`, `@relation("...")`
    present (its exact contents are Prisma's own two-sided-match problem,
    not re-validated here).
    """
    declarations = []
    for name, defn in (schema.get('definitions') or {}).items():
        if not name.startswith('__') or not isinstance(defn, dict):
            continue
        entity = name.removeprefix('__')
        for dar in get_direct_attachment_fk_props(defn):
            declarations.append((entity, dar['relation_name']))

    if not declarations:
        return

    path = Path(prisma_schema_path)
    if not path.exists():
        raise SchemaValidationError(
            f"Prisma schema not found at {path} — required for direct-attachment "
            f"FK validation."
        )
    model_bodies = dict(_iter_model_blocks(path.read_text()))
    body = model_bodies.get('attachment') or ''

    missing = []
    for entity, relation_name in declarations:
        field_name = f"{entity}_{relation_name}"
        pattern = re.compile(
            rf'^\s*{re.escape(field_name)}\s+{re.escape(entity)}\?', re.MULTILINE
        )
        if not pattern.search(body):
            missing.append((entity, relation_name, field_name))

    if missing:
        examples = "\n\n".join(
            f"  # {entity}.{relation_name}\n"
            f"  {field_name:<22} {entity}? @relation(\"{to_pascal_case(entity)}{to_pascal_case(relation_name)}\")"
            for entity, relation_name, field_name in missing
        )
        raise SchemaValidationError(
            "Direct-attachment FK reverse-field validation failed — the "
            "following `x-relationship: {target: attachment, type: direct}` "
            "declarations have no matching back-reference field on "
            "prisma/schema.prisma's `attachment` model:\n\n"
            + ", ".join(f"{e}.{r}" for e, r, _ in missing) + "\n\n"
            "Add to the `attachment` model (one line per declaration):\n\n"
            + examples + "\n\n"
            "See docs/knowledge/schema-yaml-configuration.md \"Direct "
            "Attachment FK\"."
        )


def validate_write_once_stub_asymmetry(entries: list[dict], manifest) -> None:
    """cmd_941 gate 1: reject a lopsided write-once side-effect implementation.

    Unlike every other validate_* in this file, this one runs at the END of
    generate() — after all write-once stubs have been written for this run —
    because the thing it inspects (whether a stub is still the pristine
    generator render or was hand-edited) only exists once `_write_stub()` has
    populated `manifest`'s stub history for this run. It is still "the
    generation-time gate" (cmd_941 gate 1): it fails the run (nonzero exit)
    before generate() reports success, which is what makes it a gate rather
    than a passive observation.

    Coarse and cheap on purpose (per ruling): this never reads what a stub's
    body actually does. It only asks "was this file's content ever hand-
    edited away from a known pristine render of its current stub template?"
    (see `manifest.is_stale_stub`) — file-level, not field-level. A create
    hook can reference any number of other models; the gate does not care
    which. Its only signal is: create is implemented, but the update or
    delete hook for the same entity is not — and edit/delete generation is
    not turned off — meaning nothing runs to mirror whatever side effect the
    create hook introduced.

    `entries` is one dict per entity where these stubs are written (`model ==
    parent` in generate()'s loop), each with keys `parent`, `create_path`,
    `update_path`, `delete_path`, `can_edit`, `can_delete` (`can_edit`/
    `can_delete` mirror the entity's own `x-generate.edit`/`.delete`).
    """
    def _implemented(path: Path) -> bool:
        # _write_stub() always leaves the file on disk by the time this runs
        # (creates it if missing), so existence itself is not the signal —
        # whether its content still matches a known pristine render is.
        return not manifest.is_stale_stub(path, sha256_file(path))

    violations = []
    for e in entries:
        if not _implemented(e['create_path']):
            continue
        pairs = [('update', e['update_path'], e['can_edit']),
                 ('delete', e['delete_path'], e['can_delete'])]
        for kind, path, can_do in pairs:
            if can_do and not _implemented(path):
                violations.append((e['parent'], kind, path))

    if violations:
        lines = "\n".join(
            f"  - {parent}: service_after_create.ts is implemented, but "
            f"service_after_{kind}.ts is still the untouched stub ({path})"
            for parent, kind, path in violations
        )
        raise SchemaValidationError(
            "Write-once side-effect asymmetry — one or more entities "
            "implement service_after_create.ts (writes/updates/deletes "
            "another model) without a matching hook on the operations that "
            "can undo or repeat that effect:\n\n"
            + lines + "\n\n"
            "This is a coarse, file-level check (cmd_941 gate 1) — it does not "
            "read what the create hook does, only that its update/delete "
            "counterpart for the same entity is still untouched. Pick one "
            "per entity listed above:\n"
            "  1. Implement the corresponding service_after_update.ts / "
            "service_after_delete.ts stub (even a no-op with a comment "
            "explaining why nothing needs to mirror the create hook), or\n"
            "  2. Set x-generate.edit / x-generate.delete to false for that "
            "entity so the operation this gate is protecting against cannot "
            "happen at all."
        )


def _own_properties(defn: dict) -> dict:
    """Properties declared directly on `defn`, including inline (non-$ref)
    allOf branches, but NOT recursing into $ref'd definitions.

    Used instead of get_entity_properties() (which merges the *whole* allOf
    chain) so a paired entity's view (`inventory`, `allOf: [{$ref: __inventory},
    {...}]`) does not re-report fields already owned by its raw counterpart
    (`__inventory`) — each field is checked exactly once, from whichever
    definition actually declares it.
    """
    props = dict(defn.get('properties') or {})
    for item in defn.get('allOf', []):
        if '$ref' not in item:
            props.update(item.get('properties') or {})
    return props


def validate_defaults_cross_schema(schema: dict, prisma_schema_path: str | Path) -> None:
    """Fail if any json_schema.yaml field declares `default:` but the
    corresponding Prisma column has no `@default(...)`.

    The two schemas independently carry `default` values (json `fields.X.default:`
    vs Prisma `@default(...)`) with no automatic sync between them — a json
    `default:` with no matching Prisma `@default()` silently produces a form
    that appears to have a default in the UI but inserts NULL/nothing at the
    DB layer on create. The reverse (Prisma has `@default()`, json doesn't) is
    NOT an error: that's a valid Category C decision to not auto-fill the UI
    field (e.g. attachment.type has `@default(0)` in Prisma with no matching
    json `default:`, deliberately). (cmd_574, 2026-08-05)
    """
    path = Path(prisma_schema_path)
    if not path.exists():
        raise SchemaValidationError(
            f"Prisma schema not found at {path} — required for default cross-schema validation."
        )
    prisma_models = parse_prisma_schema(path)
    defs = schema.get('definitions') or {}

    errors: list[str] = []
    for def_key, defn in defs.items():
        if not isinstance(defn, dict) or not _SNAKE_CASE.match(def_key):
            continue
        model_name = _resolve_backing_model_name(def_key, defs)
        model = prisma_models.get(model_name)
        if model is None:
            continue
        props = _own_properties(defn)
        for field_name, field_def in props.items():
            if not isinstance(field_def, dict) or 'default' not in field_def:
                continue
            pf = model.fields.get(field_name)
            if pf is None or not pf.has_default:
                errors.append(
                    f"Definition '{def_key}', property '{field_name}': json schema declares "
                    f"default={field_def['default']!r} but Prisma model '{model_name}' has no "
                    f"@default() for this column."
                )

    if errors:
        bullet_list = '\n'.join(f"  • {e}" for e in errors)
        raise SchemaValidationError(
            f"json_schema.yaml `default:` entries without a matching Prisma @default() — "
            f"{len(errors)} field(s):\n\n{bullet_list}\n\n"
            f"Fix by either adding @default(...) to the Prisma column in schema.prisma, "
            f"or removing default: from the json schema field.\n"
        )


def validate_submit_on_default_matches_prisma(schema: dict, prisma_schema_path: str | Path) -> None:
    """Fail if an `x-approval.submit_on` entity's own json_schema.yaml
    `default:` for the submit_on field disagrees in *value* with the actual
    Prisma `@default(...)` for that column.

    Deliberately narrower than validate_defaults_cross_schema() above: that
    check only catches a json `default:` with NO matching Prisma `@default()`
    at all (presence), never a *value*-level disagreement when both sides
    declare a default (e.g. json `default: draft` vs Prisma
    `@default(pending)` -- both "have" a default, so the presence check
    passes). Comparing default *values* on every field generally would be
    too broad: Category A/C (schema_deriver.py) makes an intentional
    both-sides-differ-in-kind case unremarkable outside x-approval (e.g. a
    field where Prisma carries a storage-layer default that the json schema
    deliberately does not mirror into the UI).

    Within `x-approval.submit_on`, though, a value mismatch is never
    intentional: `approval_lockdown_context()` (generators.py) locks every
    row whose value equals submit_on's own value, and json_schema.yaml's
    `default:` for that same field is the pre-submission value new rows are
    declared to start at. If Prisma's real column default silently drifts
    to equal submit_on's value instead, every freshly created row is born
    already locked -- exactly the drift found in goods_receipt_line /
    inventory_reservation (`status`, commit `900ce04`, undetected for 5
    days -- cmd_1016/cmd_1017).

    Only entities that declare `x-approval.submit_on` are in scope, and
    only for the one field submit_on names. A field with no json `default:`
    declared at all is skipped (nothing to cross-check -- Category A
    auto-reflection is fine here too), as is a Prisma column with no
    `@default()` at all (that half of the gap is already covered by
    validate_defaults_cross_schema() above).
    """
    path = Path(prisma_schema_path)
    if not path.exists():
        raise SchemaValidationError(
            f"Prisma schema not found at {path} — required for submit_on default validation."
        )
    prisma_models = parse_prisma_schema(path)
    defs = schema.get('definitions') or {}

    errors: list[str] = []
    for def_key, defn in defs.items():
        if not isinstance(defn, dict) or not _SNAKE_CASE.match(def_key):
            continue
        # x-approval lives on the raw ('__'-prefixed) entity (generators.py
        # `_raw_def()`); a paired view's own `defn` simply won't have it, so
        # no dedup logic is needed here -- each submit_on is only ever
        # findable once, straight off whichever definition declares it.
        submit_on_raw = approval_key.get_or_empty(defn).get('submit_on') or {}
        if not submit_on_raw:
            continue
        if len(submit_on_raw) != 1:
            # Malformed shape (generators.py's resolve_approval_submit_on()
            # raises ValueError on this during generation) -- not this
            # check's job to report, skip and let that raise downstream.
            continue
        field_name = next(iter(submit_on_raw))
        field_def = _own_properties(defn).get(field_name)
        if not isinstance(field_def, dict) or 'default' not in field_def:
            continue
        model_name = _resolve_backing_model_name(def_key, defs)
        model = prisma_models.get(model_name)
        if model is None:
            continue
        pf = model.fields.get(field_name)
        if pf is None or not pf.has_default or pf.default_is_dynamic:
            continue
        json_default = field_def['default']
        if json_default != pf.default_value:
            errors.append(
                f"Definition '{def_key}', x-approval.submit_on field '{field_name}': "
                f"json schema declares default={json_default!r} but Prisma model "
                f"'{model_name}' has @default({pf.default_value!r}) — newly created "
                f"rows would start already at (or drift toward) a locked value."
            )

    if errors:
        bullet_list = '\n'.join(f"  • {e}" for e in errors)
        raise SchemaValidationError(
            f"x-approval.submit_on default value mismatch between json_schema.yaml and "
            f"Prisma schema.prisma — {len(errors)} field(s):\n\n{bullet_list}\n\n"
            f"Fix by aligning schema.prisma's @default(...) to match json_schema.yaml's "
            f"declared default: for the submit_on field (json_schema.yaml is canonical).\n"
        )


# ---------------------------------------------------------------------------
# x-import-key visibility contract (cmd_394 §8, DP-1a)
# ---------------------------------------------------------------------------
_EXPORT_SYSTEM_FIELDS = {
    'id', 'created_at', 'updated_at', 'creator_id', 'updater_id',
    'organization_id', 'tenant_id',
}


def _is_export_scalar_type(prop_def: dict) -> bool:
    ptype = prop_def.get('type')
    if isinstance(ptype, list):  # nullable scalar, e.g. ['string', 'null']
        return True
    return ptype in ('string', 'integer', 'number', 'boolean')


def _compute_export_visibility(def_key: str, defn: dict, defs: dict) -> tuple[set, set]:
    """Standalone (schema-only) mirror of build_context.py's
    export_scalar_fields / x_relationships_list computation — kept in sync by
    hand (see cmd_394 §8). Returns (export_scalar_fields, fk_display_cols) for
    the base entity `def_key`.

    fk_display_cols uses the DP-2 naming ('{relation}_{labelField}'), so a
    dotted x-import-key is visible only when the FK's own labelField equals
    the dotted key's field AND is a plain string (not a composite list —
    composite labelFields are excluded from export entirely, cmd_351).
    """
    gen_cfg = defs.get(f'{def_key}_detail', {}).get('x-generate') or defn.get('x-generate') or {}
    props = defn.get('properties', {})
    parent_rels = get_parent_relationships(defn)
    # cmd_420: also exclude FKs to internal bridge models (approvable_id,
    # inventory_transactionable_id, ...) — invisible to get_parent_relationships()
    # alone, see get_internal_bridge_fk_prop_names() docstring.
    fk_prop_names = {r['prop_name'] for r in parent_rels} | get_internal_bridge_fk_prop_names(defn, {'definitions': defs})
    candidates = gen_cfg.get('fields') or list(props.keys())
    view_visible = set(candidates)
    export_scalar_fields = {
        f for f in candidates
        if f not in _EXPORT_SYSTEM_FIELDS
        and f not in fk_prop_names
        and f in props
        and _is_export_scalar_type(props[f])
        and not is_write_only_prop(props[f])  # cmd_801: credential material, never exported
    }
    # DP-1 UNION (build_context.py): non-dotted x-import-key fields already in
    # the view-visible allowlist are unioned in, mirrored here so this
    # function agrees with what actually gets exported.
    _import_key_raw = defn.get('x-import-key') or []
    if isinstance(_import_key_raw, str):
        _import_key_raw = [_import_key_raw]
    for _f in _import_key_raw:
        if '.' not in _f and _f not in export_scalar_fields and _f in view_visible:
            export_scalar_fields.add(_f)
    fk_display_cols = {
        f"{r['prop_name'].removesuffix('_id')}_{r['label_field']}"
        for r in parent_rels
        if isinstance(r['label_field'], str)
    }
    return export_scalar_fields, fk_display_cols


def _state_machine_reachable_states(
    initial_states: set[str], edges: list[tuple[str, str]],
) -> set[str]:
    """States reachable from `initial_states` via zero or more `edges` hops
    (Issue #696 state-transition Stage 1 PR2a-2's unreachable-state check)."""
    adjacency: dict[str, list[str]] = {}
    for from_state, to_state in edges:
        adjacency.setdefault(from_state, []).append(to_state)
    seen = set(initial_states)
    stack = list(initial_states)
    while stack:
        current = stack.pop()
        for nxt in adjacency.get(current, []):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _exclusive_parents_errors(schema: dict) -> list[str]:
    """Errors for every child entity declaring `x-exclusive-parents`.

    The key lists the parent entities that each own the child through their own
    nullable structural FK (one is filled per row). It is only meaningful when
    every listed parent embeds the child as a one-to-many DataGrid child, so
    anything else is rejected rather than ignored.
    """
    defs = schema.get('definitions', {})
    errors: list[str] = []
    for child, _ in defs.items():
        if child.startswith('__'):
            continue
        child_def = _raw_def(child, schema)
        if 'x-exclusive-parents' not in child_def:
            continue
        where = f"Entity '{child}': x-exclusive-parents"
        declared = child_def['x-exclusive-parents']
        if (not isinstance(declared, list)
                or not all(isinstance(n, str) and n for n in declared)):
            errors.append(f"{where} must be a list of parent entity names.")
            continue
        if len(declared) < 2:
            errors.append(
                f"{where} must list at least 2 parent entities, got {len(declared)}; "
                f"the key hides the other parents' FK columns, so a single parent has nothing to hide."
            )
        if len(set(declared)) != len(declared):
            dups = sorted(n for n, k in Counter(declared).items() if k > 1)
            errors.append(f"{where} lists duplicate entities: {dups}.")
        if child in declared:
            errors.append(f"{where} must not list the child itself ('{child}').")
        child_props = child_def.get('properties', {})
        child_required = set(child_def.get('required') or ())
        for parent in dict.fromkeys(declared):
            if parent == child:
                continue
            if parent not in defs and f'__{parent}' not in defs:
                errors.append(f"{where} lists unknown entity '{parent}'.")
                continue
            entries = [e for e in _extract_children_of(defs.get(parent) or {}, schema)
                       if e['name'] == child]
            grid = [e for e in entries
                    if e.get('output_type') not in ('list', 'comments')
                    and (e.get('relationship') or {}).get('type') != 'many-to-many']
            if not grid:
                if entries:
                    errors.append(
                        f"{where}: '{parent}' embeds '{child}' as an x-outputType list/comments or "
                        f"many-to-many child; the key applies to one-to-many DataGrid children only."
                    )
                else:
                    errors.append(
                        f"{where}: '{parent}' does not have '{child}' as a one-to-many child "
                        f"(no array property of '{parent}' references it)."
                    )
                continue
            fks: set[str] = set()
            for entry in grid:
                fks |= resolve_parent_fk_props(entry, child_def, parent)
            missing = sorted(fk for fk in fks if fk not in child_props)
            if missing:
                errors.append(
                    f"{where}: the parent FK column(s) {missing} that '{parent}' uses to own "
                    f"'{child}' do not exist on '{child}'."
                )
            for fk in sorted(fks & set(child_props)):
                prop_type = child_props[fk].get('type') if isinstance(child_props[fk], dict) else None
                if fk in child_required or not (isinstance(prop_type, list) and 'null' in prop_type):
                    errors.append(
                        f"{where}: the FK '{child}.{fk}' to '{parent}' is required. A row added "
                        f"from another listed parent's screen cannot set it, so it must be nullable."
                    )
    return errors


def _child_custom_component_errors(schema: dict) -> list[str]:
    """Errors for an `x-custom-component` on an array property that points at a child entity.

    On such a property the key replaces the child's generated grid: `upsert` on the
    parent's edit form, `view` on its view page (code-generation-custom-extensions.md,
    "On a child array property"; Issue #1465). Only a grid child has that grid, so the
    key on a list, comment or many-to-many child, or a target other than `upsert` /
    `view`, would have no effect: refused (fail closed) rather than silently ignored.
    """
    defs = schema.get('definitions', {})
    errors: list[str] = []
    for def_key, entry in defs.items():
        if def_key.startswith('__') or not isinstance(entry, dict):
            continue
        m2m = {
            name for name, rel in (entry.get('x-relationships') or {}).items()
            if isinstance(rel, dict) and rel.get('type') == 'many-to-many'
        }
        for prop_name, prop_def in get_entity_properties(def_key, schema).items():
            if not isinstance(prop_def, dict) or 'x-custom-component' not in prop_def:
                continue
            if prop_def.get('type') != 'array' or not (prop_def.get('items') or {}).get('$ref'):
                continue
            where = f"Definition '{def_key}', property '{prop_name}': x-custom-component"
            xc = prop_def['x-custom-component']
            targets = xc.get('target') if isinstance(xc, dict) else None
            if not isinstance(targets, list) or not targets or any(t not in ('upsert', 'view') for t in targets):
                errors.append(
                    f"{where} on a child array property takes `target`, a non-empty list of "
                    f"`upsert` (edit form) and `view` (view page); got {targets!r}."
                )
                continue
            output_type = prop_def.get('x-outputType') or prop_def.get('outputType')
            if output_type in ('list', 'comments') or prop_name in m2m:
                kind = 'a many-to-many list' if prop_name in m2m else f"an `x-outputType: {output_type}` child"
                errors.append(
                    f"{where} replaces a child's generated grid, but {kind} has no grid: the key "
                    f"would have no effect. Remove it, or draw the child as a grid (no x-outputType)."
                )
    return errors


def _create_inline_errors(schema: dict) -> list[str]:
    """Errors for every field declaring `x-create-inline`.

    The key makes a many-to-one FK field also offer "Create new": the target's own
    generated form opens in a dialog and, once saved, the new record is selected. The
    dialog reuses the target's form and save action, so the declaration is only accepted
    for targets whose own create path is safe to run from inside another form. Every
    other shape is an error (fail closed), never silently ignored: a schema author who
    declared the key expects the control to exist.
    """
    defs = schema.get('definitions', {})
    errors: list[str] = []
    for def_key in defs:
        if def_key.startswith('__') or not _SNAKE_CASE.match(def_key):
            continue
        for prop_name, prop_def in get_entity_properties(def_key, schema).items():
            if not isinstance(prop_def, dict) or 'x-create-inline' not in prop_def:
                continue
            flag = prop_def['x-create-inline']
            where = f"Definition '{def_key}', property '{prop_name}': x-create-inline"
            if not isinstance(flag, bool):
                errors.append(f"{where} must be true or false, got {flag!r}.")
                continue
            if not flag:
                continue
            rel = prop_def.get('x-relationship') or {}
            rel_type = rel.get('type')
            target = rel.get('target', '')
            if rel_type != 'many-to-one' or not target:
                kind = {
                    'one-to-one': 'a one-to-one selector',
                    'one-to-one_bridge': 'a one-to-one bridge',
                    'direct': 'a direct attachment',
                }.get(rel_type, 'not a many-to-one relation')
                errors.append(
                    f"{where} is only supported on a many-to-one foreign-key field "
                    f"(`x-relationship: {{type: many-to-one, target: ...}}`); this field is {kind}."
                )
                continue
            if target not in defs and f'__{target}' not in defs:
                continue  # an unknown target is already reported by the relationship checks
            raw = _raw_def(target, schema)
            target_view = defs.get(target) or {}
            target_where = f"{where} points at '{target}', which"
            if target_view.get('x-internal') or raw.get('x-internal'):
                errors.append(f"{target_where} is x-internal and has no generated form.")
                continue
            gen = target_view.get('x-generate') or raw.get('x-generate') or {}
            core_flags = ('list', 'view', 'new', 'edit', 'delete', 'api')
            if not gen or all(gen.get(k) is False for k in core_flags):
                errors.append(
                    f"{target_where} has no generated pages (an internal or bridge entity), "
                    f"so there is no form to open."
                )
                continue
            if gen.get('new') is False:
                errors.append(
                    f"{target_where} has no create form (`x-generate.new: false`), so a user "
                    f"cannot create one from here either."
                )
            if approval_key.has(raw):
                errors.append(
                    f"{target_where} declares x-approval: creating it starts an approval flow, "
                    f"so the new record could not be used at once."
                )
            if raw.get('x-payment'):
                errors.append(
                    f"{target_where} declares x-payment: saving it redirects to a hosted "
                    f"checkout page, which cannot happen inside a dialog."
                )
            if get_self_only_flags(target_view)[0] or get_self_only_flags(raw)[0]:
                errors.append(
                    f"{target_where} declares x-self-only: the record belongs to its creator, "
                    f"so creating it from another entity's form is ambiguous."
                )
            nested = sorted(
                name for name, p in get_entity_properties(target, schema).items()
                if isinstance(p, dict) and p.get('x-create-inline') is True
            )
            if nested:
                errors.append(
                    f"{target_where} itself declares x-create-inline on {nested}. The dialog "
                    f"shows the target's form, which must not open a further dialog "
                    f"(nesting depth is 1)."
                )
    return errors


# `enabled` switches the Expo app on; every other key is an optional release setting (Issue #987). An absent
# key is left out of mobile/app.json and mobile/eas.json, so a development schema sets `enabled` alone.
_MOBILE_GENERATOR_KEYS = frozenset({
    'enabled', 'slug', 'version', 'android_package', 'ios_bundle_identifier', 'icon', 'splash', 'eas',
    'updates', 'development_client', 'api_base_url',
})
_MOBILE_SPLASH_KEYS = frozenset({'image', 'background_color', 'image_width'})
_MOBILE_EAS_KEYS = frozenset({'project_id', 'owner'})
_MOBILE_UPDATES_KEYS = frozenset({'enabled'})
_MOBILE_API_PROFILES = ('development', 'preview', 'production')

_MOBILE_SLUG_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
_MOBILE_VERSION_RE = re.compile(r'^\d+\.\d+\.\d+$')
# Android application id: two or more segments, each a letter then letters, digits or underscores.
_MOBILE_ANDROID_PACKAGE_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$')
# iOS bundle identifier: letters, digits, hyphens and periods, at least two segments.
_MOBILE_IOS_BUNDLE_RE = re.compile(r'^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$')
_MOBILE_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
_MOBILE_OWNER_RE = re.compile(r'^[A-Za-z0-9_-]+$')
_MOBILE_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
# A path inside the repository: relative, forward slashes, no `..` segment.
_MOBILE_ASSET_RE = re.compile(r'^(?!/)(?!.*(^|/)\.\.(/|$))[A-Za-z0-9_./-]+\.png$')


def mobile_settings(schema: dict) -> dict:
    """The `x-generator.mobile` block (validated by validate_generator_config), or {} when absent."""
    gen = schema.get('x-generator')
    mobile = gen.get('mobile') if isinstance(gen, dict) else None
    return mobile if isinstance(mobile, dict) else {}


def _check_sub_block(block: dict, key: str, allowed: frozenset, where: str, errors: list[str]) -> dict:
    """The mapping at block[key], recording an error when it is not a mapping or has unknown keys."""
    value = block[key]
    if not isinstance(value, dict):
        errors.append(f"{where}.{key} must be a mapping.")
        return {}
    unknown = sorted(str(k) for k in value if k not in allowed)
    if unknown:
        errors.append(f"{where}.{key} has unknown key(s) {unknown}; supported: {sorted(allowed)}.")
    return value


def _validate_mobile_block(gen: dict) -> list[str]:
    """Errors for `x-generator.mobile`: `enabled` plus the optional release settings of Issue #987."""
    errors = _validate_enabled_only_block(gen, 'mobile', _MOBILE_GENERATOR_KEYS)
    block = gen.get('mobile')
    if not isinstance(block, dict):
        return errors
    where = 'x-generator.mobile'

    def check_str(key: str, value, pattern: re.Pattern, hint: str, at: str = where) -> None:
        if not isinstance(value, str) or not pattern.match(value):
            errors.append(f"{at}.{key} must be {hint}, got {value!r}.")

    if 'slug' in block:
        check_str('slug', block['slug'], _MOBILE_SLUG_RE, 'lowercase letters, digits and single hyphens (e.g. `my-app`)')
    if 'version' in block:
        check_str('version', block['version'], _MOBILE_VERSION_RE, 'a version `MAJOR.MINOR.PATCH` (e.g. `1.2.0`)')
    if 'android_package' in block:
        check_str('android_package', block['android_package'], _MOBILE_ANDROID_PACKAGE_RE,
                  'an Android application id such as `com.example.myapp`')
    if 'ios_bundle_identifier' in block:
        check_str('ios_bundle_identifier', block['ios_bundle_identifier'], _MOBILE_IOS_BUNDLE_RE,
                  'an iOS bundle identifier such as `com.example.myapp`')
    if 'icon' in block:
        check_str('icon', block['icon'], _MOBILE_ASSET_RE, 'a relative .png path inside the repository')
    if 'development_client' in block and not isinstance(block['development_client'], bool):
        errors.append(f"{where}.development_client must be a boolean (true/false), got {block['development_client']!r}.")
    if 'splash' in block:
        splash = _check_sub_block(block, 'splash', _MOBILE_SPLASH_KEYS, where, errors)
        if isinstance(block['splash'], dict) and 'image' not in splash:
            errors.append(f"{where}.splash.image is required when splash is set.")
        if 'image' in splash:
            check_str('image', splash['image'], _MOBILE_ASSET_RE, 'a relative .png path inside the repository',
                      f'{where}.splash')
        if 'background_color' in splash:
            check_str('background_color', splash['background_color'], _MOBILE_COLOR_RE, 'a color `#RRGGBB`',
                      f'{where}.splash')
        if 'image_width' in splash:
            w = splash['image_width']
            if isinstance(w, bool) or not isinstance(w, int) or w <= 0:
                errors.append(f"{where}.splash.image_width must be a positive integer, got {w!r}.")
    eas = {}
    if 'eas' in block:
        eas = _check_sub_block(block, 'eas', _MOBILE_EAS_KEYS, where, errors)
        if 'project_id' in eas:
            check_str('project_id', eas['project_id'], _MOBILE_UUID_RE,
                      'the EAS project id (a lowercase UUID, from `eas init` or expo.dev)', f'{where}.eas')
        if 'owner' in eas:
            check_str('owner', eas['owner'], _MOBILE_OWNER_RE, 'an Expo account or organization name', f'{where}.eas')
    if 'updates' in block:
        updates = _check_sub_block(block, 'updates', _MOBILE_UPDATES_KEYS, where, errors)
        if 'enabled' in updates and not isinstance(updates['enabled'], bool):
            errors.append(f"{where}.updates.enabled must be a boolean (true/false), got {updates['enabled']!r}.")
        if updates.get('enabled') is True and 'project_id' not in eas:
            errors.append(f"{where}.updates.enabled needs {where}.eas.project_id: the update URL is "
                          "https://u.expo.dev/<project_id>.")
    if 'api_base_url' in block:
        urls = _check_sub_block(block, 'api_base_url', frozenset(_MOBILE_API_PROFILES), where, errors)
        if 'development' in urls and block.get('development_client') is not True:
            errors.append(f"{where}.api_base_url.development needs {where}.development_client: true; eas.json "
                          "has a development profile only then.")
        for profile, url in urls.items():
            at = f'{where}.api_base_url.{profile}'
            if not isinstance(url, str) or not re.match(r'^https?://[^\s/]+(/[^\s]*)?$', url):
                errors.append(f"{at} must be an http(s) URL, got {url!r}.")
                continue
            if url.endswith('/'):
                errors.append(f"{at} must not end with `/`: the app appends paths such as /api/mobile/auth/token.")
            # lib/api-base.ts throws at start in a build that is not a development build unless the URL is HTTPS.
            if profile != 'development' and not url.startswith('https://'):
                errors.append(f"{at} must start with https://: a {profile} build is not a development build, and "
                              "the app refuses a non-HTTPS API there.")
    return errors


def mobile_generation_enabled(schema: dict) -> bool:
    """True when the schema opts in to generating the Expo app under mobile/.

    Reads `x-generator.mobile.enabled`; absent means false (opt-in, default off).
    """
    gen = schema.get('x-generator')
    mobile = gen.get('mobile') if isinstance(gen, dict) else None
    return isinstance(mobile, dict) and mobile.get('enabled') is True


_AUDIT_LOG_STORAGE_GENERATOR_KEYS = frozenset({'enabled'})


def audit_log_storage_enabled(schema: dict) -> bool:
    """True when the schema opts in to generating the audit_log storage factory and jobs.

    Reads `x-generator.audit-log-storage.enabled`; absent means false (opt-in, default off).
    """
    gen = schema.get('x-generator')
    block = gen.get('audit-log-storage') if isinstance(gen, dict) else None
    return isinstance(block, dict) and block.get('enabled') is True


_EMAIL_VERIFICATION_GENERATOR_KEYS = frozenset({'enabled'})


def email_verification_enabled(schema: dict) -> bool:
    """True when the schema opts in to email verification for self-registration (Issue #1092).

    Reads `x-generator.email-verification.enabled`; absent means false (opt-in, default off).
    generate-code writes the value into `siteConfig.auth.registration.emailVerification`
    (lib/site-config.ts), which the hand-written register routes and pages read.
    """
    gen = schema.get('x-generator')
    block = gen.get('email-verification') if isinstance(gen, dict) else None
    return isinstance(block, dict) and block.get('enabled') is True


def _validate_enabled_only_block(gen: dict, name: str, allowed: frozenset) -> list[str]:
    """Errors for an `x-generator.<name>` block that accepts a boolean `enabled` and nothing else."""
    if name not in gen:
        return []
    block = gen[name]
    where = f"x-generator.{name}"
    if not isinstance(block, dict):
        return [f"{where} must be a mapping (e.g. `enabled: true`)."]
    errors: list[str] = []
    unknown = sorted(str(k) for k in block if k not in allowed)
    if unknown:
        errors.append(f"{where} has unknown key(s) {unknown}; supported: {sorted(allowed)}.")
    if 'enabled' in block and not isinstance(block['enabled'], bool):
        errors.append(f"{where}.enabled must be a boolean (true/false), got {block['enabled']!r}.")
    return errors


def validate_generator_config(schema: dict) -> None:
    """Validate the `x-generator.mobile`, `x-generator.audit-log-storage` and
    `x-generator.email-verification` blocks: a bool `enabled`, no unknown keys, and for `mobile` the
    optional release settings (see docs/knowledge/mobile-executable.md)."""
    gen = schema.get('x-generator')
    if not isinstance(gen, dict):
        return
    errors = _validate_mobile_block(gen)
    errors += _validate_enabled_only_block(gen, 'audit-log-storage', _AUDIT_LOG_STORAGE_GENERATOR_KEYS)
    errors += _validate_enabled_only_block(gen, 'email-verification', _EMAIL_VERIFICATION_GENERATOR_KEYS)
    if errors:
        raise SchemaValidationError("\n".join(errors))


def validate_schema(schema: dict) -> None:
    """Validate *schema* and raise SchemaValidationError listing all problems."""
    defs = schema.get('definitions', {})
    if not defs and not schema.get('x-scheduled-tasks'):
        # Schema uses a format without 'definitions' (e.g. OpenAPI components) —
        # nothing to validate at this level. x-scheduled-tasks (cmd_790) is the
        # one top-level, entity-agnostic key that still needs validating even
        # when 'definitions' is empty/absent, so it is excepted from this
        # early return.
        return
    errors = []

    # Entities referenced as the `items.$ref` of some *other* entity's array
    # property — i.e. rendered as an inline embedded DataGrid child on that
    # parent's form. Used by 2b2 below to distinguish a genuinely embedded
    # child entity (no `x-generate` of its own, and actually consumed as a
    # child list somewhere) from an entity that merely happens to omit
    # `x-generate` in a minimal test fixture never embedded by anything —
    # the latter is not the §15.9 hazard and must not be flagged.
    # Uses get_entity_properties() (allOf-merge aware), not a plain
    # `d.get('properties')`, so an array child declared on the *view* half
    # of an already-migrated (allOf raw+view) parent entity is still seen —
    # a plain top-level lookup finds nothing there (see the section 2 fix
    # below for the same raw/view gap).
    _embedded_child_targets = {
        (prop_def.get('items') or {}).get('$ref', '').split('/')[-1]
        for def_key in defs
        for prop_def in get_entity_properties(def_key, schema).values()
        if isinstance(prop_def, dict) and isinstance(prop_def.get('items'), dict)
    } - {''}

    # -----------------------------------------------------------------------
    # 1. Entity / definition names must be lowercase snake_case
    # -----------------------------------------------------------------------
    for def_key in defs:
        if not _SNAKE_CASE.match(def_key):
            errors.append(
                f"Definition '{def_key}': name must be lowercase snake_case "
                f"(e.g. 'my_entity', not 'MyEntity' or 'myEntity').  "
                f"The generator's naming helpers split on '_' to produce TypeScript "
                f"identifiers; an uppercase start or camelCase input will produce "
                f"broken variable and type names."
            )

    # -----------------------------------------------------------------------
    # 1b. A '_detail'-suffixed key must be a genuine Stage-3-style base/view
    #     pair: '{base}_detail' carrying x-generate + `allOf: [{$ref: '#/
    #     definitions/{base}'}]`, with '{base}' itself present in the schema
    #     (this shape is still actively exercised by this file's own test
    #     suite — test_bridge_validation.py, test_validate_import_*.py — and
    #     by convert_to_user_schema.py's legacy-schema converter, so it
    #     remains accepted). What is NOT accepted: a self-contained entity
    #     that merely happens to be named with a '_detail' suffix (no
    #     matching base, no allOf $ref to one) — that shape silently
    #     mis-scopes this file's own x-import-key eligibility check (section
    #     12 below excludes any '_detail'-suffixed key from _base_model_keys,
    #     assuming it is always the split's carrier) instead of erroring
    #     (cmd_746, 2026-08-14 proj_h demo: build passed but generated code
    #     was inconsistent for a self-contained 'endorsement_detail' entity
    #     until it was renamed). See docs/knowledge/schema-restructuring-
    #     build-order.md "Current entity-naming convention (cmd_409)" — new
    #     entities should generally avoid this suffix entirely, but the
    #     paired form is not itself an error.
    # -----------------------------------------------------------------------
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue  # already reported above
        if def_key.startswith('__') or not def_key.endswith('_detail'):
            continue
        if not isinstance(defn, dict):
            continue
        base_key = def_key[:-len('_detail')]
        allof_refs = {
            (item.get('$ref') or '').split('/')[-1]
            for item in (defn.get('allOf') or [])
            if isinstance(item, dict)
        }
        if base_key in defs and base_key in allof_refs:
            continue  # genuine Stage-3 base/view pair — accepted
        errors.append(
            f"Definition '{def_key}': entity names ending in '_detail' are "
            f"reserved for the base/view split naming convention (cmd_409) — "
            f"a '{def_key}' definition must carry `allOf: [{{$ref: "
            f"'#/definitions/{base_key}'}}]` with a matching '{base_key}' "
            f"definition present.  This definition is self-contained (no such "
            f"allOf/base pair), which silently mis-scopes this file's own "
            f"x-import-key eligibility check (section 12) and "
            f"convert_to_user_schema.py's legacy converter instead of "
            f"erroring.  Rename to a name that does not end in '_detail' "
            f"(e.g. '{base_key}' or a more specific business name), or add "
            f"the matching '{base_key}' base definition and allOf $ref if a "
            f"base/view split was genuinely intended."
        )

    # -----------------------------------------------------------------------
    # 2. Per-property relationship checks
    # -----------------------------------------------------------------------
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue  # already reported; can't safely inspect properties
        if def_key.startswith('__'):
            # Raw base entity (build_user_schema.py's allOf[0] target for its
            # view entity, e.g. `__role` for `role`) — its properties are
            # already covered via the view entity below through
            # get_entity_properties()'s allOf merge. Checking it again here
            # under its own def_key would just duplicate every finding.
            continue

        # get_entity_properties()/get_entity_required() resolve the allOf
        # merge (raw base + view overlay) that build_user_schema.py produces
        # for any entity already present in prisma/schema.prisma — a plain
        # `defn.get('properties', {})` sees nothing for those (their fields
        # live on the allOf[0]-referenced `__x` base, not on `x` itself) and
        # silently skips every per-property check below for ~40% of a
        # typical schema's entities (cmd_746/747 A1/B1 injection testing
        # caught this: deviations added to an already-migrated entity went
        # undetected until this fix).
        props = get_entity_properties(def_key, schema)
        req_set = get_entity_required(def_key, schema)
        for prop_name, prop_def in props.items():
            rel = prop_def.get('x-relationship', {})
            if not rel or rel.get('type') not in ('many-to-one', 'one-to-one', 'one-to-one_bridge'):
                continue

            target      = rel.get('target', '')
            label_field = rel.get('labelField')

            # 2a. FK field must end with _id
            if not _ID_SUFFIX.search(prop_name):
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"FK fields that carry x-relationship must end in '_id' "
                    f"(e.g. rename to '{prop_name}_id').  "
                    f"The generator strips the '_id' suffix to derive the Prisma "
                    f"relation object name used in include clauses, TypeScript types, "
                    f"and React component props."
                )

            # 2a2. A field cannot simultaneously be a plain enum-valued column
            # (`enum:` — a fixed set of literal values, rendered as a select)
            # and a required FK reference (`x-relationship` — a pointer to
            # another entity's row, rendered as an autocomplete). The two
            # value shapes are incompatible: nativeEnum/int-enum derivation
            # (schema_deriver.py) and FK relation derivation both claim the
            # same column, and required: true forces the contradiction to be
            # load-bearing rather than just dead config (cmd_746/747, A1).
            if 'enum' in prop_def and prop_name in req_set:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"declares both `enum: {prop_def.get('enum')!r}` and "
                    f"`x-relationship` (FK to '{target}'), and is required. "
                    f"A column cannot be both a fixed-choice enum value and a "
                    f"foreign-key reference. Remove `enum:` if this is a "
                    f"genuine FK, or remove `x-relationship:` if this is a "
                    f"genuine enum column."
                )

            # 2b. Relationship target must exist in definitions
            if target and target not in defs:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-relationship target '{target}' is not defined in the schema.  "
                    f"Add a '{target}' definition or correct the target name."
                )
                continue  # can't check further without the target

            if not target:
                continue

            # 2b2. FK target must be an independent entity (its own
            # x-generate block, per docs/knowledge/schema-yaml-configuration.md
            # §15.9), not an embedded child (rendered only as an inline
            # DataGrid on its parent's form, with no x-generate block of its
            # own and therefore no Prisma model page/route the FK could link
            # to). Generator gap confirmed as a build-breaking TypeScript
            # error, not merely a style issue (cmd_746/747, B1). Gated on
            # _embedded_child_targets (not just "x-generate absent") so an
            # entity that merely omits x-generate in an unrelated minimal
            # test fixture — never actually embedded as anyone's array child
            # — is not false-flagged.
            #
            # Also skip when the FK's *own* entity carries entity-level
            # `x-internal` (schema-yaml-configuration.md §4.5): such an
            # entity (e.g. `reaction`, api: custom / page: false / embed:
            # false) is never rendered through the standard DataGrid-
            # column / autocomplete pipeline §15.9 is about — its FK fields
            # are hand-coded, so a target lacking `x-generate` is not a
            # hazard there. Confirmed against the real default schema:
            # `reaction.comment_id` legitimately targets `comment` (a
            # backing-only entity, no x-generate, also embedded elsewhere
            # as a DataGrid child) — without this guard the unmodified
            # default schema itself fails validate:schema.
            target_def = defs.get(target, {})
            if (
                target in _embedded_child_targets
                and isinstance(target_def, dict)
                and 'x-generate' not in target_def
                and not defn.get('x-internal')
            ):
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-relationship target '{target}' is an embedded child "
                    f"entity (rendered as an inline DataGrid child elsewhere, "
                    f"no `x-generate` block of its own — see "
                    f"schema-yaml-configuration.md §15.9) and cannot be "
                    f"referenced by FK. Either add an `x-generate` block to "
                    f"'{target}' (making it independent, at least "
                    f"`list: true`), or point '{prop_name}' at '{target}''s "
                    f"parent entity instead."
                )

            target_props = get_entity_properties(target, schema)

            # 2c. labelField (string | dotted path | list of either) must
            # resolve through the target's properties / outbound relations.
            if label_field:
                try:
                    resolve_label_paths(label_field, target, schema)
                except ValueError as exc:
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}': {exc}"
                    )

            # 2d. If no labelField, the target must have a 'name' field (fallback label)
            if not label_field and 'name' not in target_props:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"relationship target '{target}' has no 'name' field and no "
                    f"labelField is set in x-relationship.  "
                    f"The generator falls back to '.name' in DataGrid columns and "
                    f"autocomplete displays; without it those will render empty.  "
                    f"Either add a 'name: {{type: string}}' field to '{target}' "
                    f"or set labelField to the correct display field."
                )

            # 2e. x-autocomplete-context (DP-5, cmd_377/379): field names must
            # exist on THIS entity. formValues are pulled from the form
            # instance that holds this FK field (the caller), not from the
            # relationship target — see the autocomplete filter hook design.
            actx = prop_def.get('x-autocomplete-context')
            if actx is not None:
                if not isinstance(actx, list) or not all(isinstance(f, str) for f in actx):
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}': "
                        f"x-autocomplete-context must be a list of field name strings."
                    )
                else:
                    if rel.get('type') != 'many-to-one':
                        errors.append(
                            f"Definition '{def_key}', property '{prop_name}': "
                            f"x-autocomplete-context only takes effect on a "
                            f"'many-to-one' x-relationship; on '{rel.get('type')}' "
                            f"the generated picker would ignore it.  Remove the key "
                            f"or make the relationship many-to-one."
                        )
                    for field_name in actx:
                        if field_name not in props:
                            errors.append(
                                f"Definition '{def_key}', property '{prop_name}': "
                                f"x-autocomplete-context references field '{field_name}', "
                                f"which is not a property of '{def_key}'.  "
                                f"formValues are pulled from this entity's own form state, "
                                f"not from the relationship target '{target}'."
                            )
                        elif not _autocomplete_context_field_in_form_state(props[field_name]):
                            errors.append(
                                f"Definition '{def_key}', property '{prop_name}': "
                                f"x-autocomplete-context references field '{field_name}', "
                                f"whose generated form control keeps its value in a ref "
                                f"rather than React state (a plain text, number, decimal "
                                f"or uri field), so the form has no variable to send.  "
                                f"Name a many-to-one FK, an enum, a boolean or a date "
                                f"field instead."
                            )

    # -----------------------------------------------------------------------
    # 2f. x-server-value shape checks (cmd_556/cmd_565)
    # -----------------------------------------------------------------------
    _SERVER_VALUE_OPERATIONS = {'create', 'read', 'update', 'delete', 'import'}
    _SERVER_VALUE_DICT_KEYS = {'source', 'override_permission'}
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        props = defn.get('properties', {})
        for prop_name, prop_def in props.items():
            if not isinstance(prop_def, dict) or 'x-server-value' not in prop_def:
                continue
            sv = prop_def['x-server-value']
            if isinstance(sv, str):
                if sv != 'actor':
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}': "
                        f"x-server-value string form only supports 'actor', got '{sv}'.  "
                        f"Use the dict form {{source: {sv!r}, ...}} once other sources "
                        f"are implemented, or correct the value to 'actor'."
                    )
                continue
            if isinstance(sv, dict):
                unknown_keys = set(sv.keys()) - _SERVER_VALUE_DICT_KEYS
                if unknown_keys:
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}': "
                        f"x-server-value has unknown key(s) {sorted(unknown_keys)}.  "
                        f"Allowed keys are {sorted(_SERVER_VALUE_DICT_KEYS)}."
                    )
                if sv.get('source') != 'actor':
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}': "
                        f"x-server-value.source must be 'actor' (the only implemented "
                        f"source today), got {sv.get('source')!r}."
                    )
                _override = sv.get('override_permission')
                if _override is not None and _override not in _SERVER_VALUE_OPERATIONS:
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}': "
                        f"x-server-value.override_permission must be one of "
                        f"{sorted(_SERVER_VALUE_OPERATIONS)} (lib/authz.ts Operation), "
                        f"got {_override!r}."
                    )
                continue
            errors.append(
                f"Definition '{def_key}', property '{prop_name}': "
                f"x-server-value must be the string 'actor' or a dict "
                f"{{source: 'actor', override_permission?: <Operation>}}, "
                f"got {type(sv).__name__}."
            )

    # -----------------------------------------------------------------------
    # 3. Many-to-many x-relationships labelField checks
    # -----------------------------------------------------------------------
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        x_rels = defn.get('x-relationships', {})
        for rel_prop, rel_info in x_rels.items():
            if not isinstance(rel_info, dict):
                continue
            if rel_info.get('type') != 'many-to-many':
                continue
            target      = rel_info.get('target', '')
            label_field = rel_info.get('labelField')
            if not target or target not in defs:
                continue
            target_props = get_entity_properties(target, schema)
            if label_field:
                try:
                    resolve_label_paths(label_field, target, schema)
                except ValueError as exc:
                    errors.append(
                        f"Definition '{def_key}', x-relationships '{rel_prop}': {exc}"
                    )
            elif not label_field and 'name' not in target_props:
                errors.append(
                    f"Definition '{def_key}', x-relationships '{rel_prop}': "
                    f"many-to-many target '{target}' has no 'name' field and no "
                    f"labelField is set.  Autocomplete labels in FormUpsert will be "
                    f"empty.  Add 'name' to '{target}' or set labelField."
                )

    # -----------------------------------------------------------------------
    # 4. x-generate entity-level constraints (chart fields, comment children)
    # -----------------------------------------------------------------------
    from generate_types import extract_entities
    try:
        entities = extract_entities(schema)
    except ValueError as exc:
        errors.append(str(exc))
        entities = []

    for entity in entities:
        model     = entity['model']
        # x-display lives on the raw entity (__model); fall back to the bare
        # key for special pass-through entities with no raw counterpart
        # (e.g. 'setting', whose allOf proxies the 'user' view directly).
        model_def = defs.get(f'__{model}', defs.get(model, {}))
        props     = get_entity_properties(model, schema)

        # 4a. Chart requires start/end fields to exist
        xdisplay  = model_def.get('x-display') or {}
        chart_cfg = xdisplay.get('chart') if isinstance(xdisplay, dict) else None
        if chart_cfg:
            start_f = chart_cfg.get('start_field', 'start_time')
            end_f   = chart_cfg.get('end_field', 'end_time')
            if start_f not in props:
                errors.append(
                    f"Entity '{model}': x-display.chart references start_field '{start_f}' "
                    f"but that field does not exist on the model.  "
                    f"Add '{start_f}: {{type: string, format: date-time}}' or set "
                    f"start_field to an existing field name."
                )
            if end_f not in props:
                errors.append(
                    f"Entity '{model}': x-display.chart references end_field '{end_f}' "
                    f"but that field does not exist on the model.  "
                    f"Add '{end_f}: {{type: string, format: date-time}}' or set "
                    f"end_field to an existing field name."
                )

        # 4b. Comment children must have a 'message' field
        for child in entity.get('children', []):
            if child.get('output_type') != 'comments':
                continue
            child_props = get_entity_properties(child['name'], schema)
            if 'message' not in child_props:
                errors.append(
                    f"Entity '{model}': child '{child['name']}' uses "
                    f"x-outputType: comments but has no 'message' field.  "
                    f"Add 'message: {{type: string, minLength: 1}}' to '{child['name']}'."
                )

    # -----------------------------------------------------------------------
    # 5. x-reservation entity-level validation
    # -----------------------------------------------------------------------
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        xres = defn.get('x-reservation')
        if not xres:
            continue
        if not isinstance(xres, dict):
            errors.append(
                f"Definition '{def_key}': x-reservation must be a mapping, got {type(xres).__name__}."
            )
            continue
        mode = xres.get('mode')
        if mode not in ('count', 'item'):
            errors.append(
                f"Definition '{def_key}': x-reservation.mode must be 'count' or 'item', got {mode!r}."
            )
            continue

        # x-reservation.actions was deprecated 2026-07-30: approval/rejection lifecycle
        # goes through approval_flow's approve/(terminal) reject, not bespoke x-reservation
        # action routes. x-reservation itself is retained, scoped to (1) inventory
        # allocation and (2) specific-resource reservation. See
        # docs/knowledge/appendix/inventory-reservation-split.md.
        if xres.get('actions'):
            errors.append(
                f"Definition '{def_key}': x-reservation.actions is deprecated — use "
                f"approval_flow's approve/(terminal) reject instead. Remove the "
                f"'actions' block."
            )

        pool   = xres.get('pool') or {}
        result = xres.get('result') or {}
        lines  = xres.get('lines')
        xres_transaction = xres.get('transaction') or {}
        strategy = xres_transaction.get('strategy', 'conditional_update')
        is_ledger_transaction = strategy == 'ledger_transaction'

        # OD-1: pool.entity is required for all modes, UNLESS the entity
        # resolves its pool via transaction.ledgerDomain (x-ledger-entities).
        ledger_domain_key = xres_transaction.get('ledgerDomain')
        if not ledger_domain_key:
            pool_entity = pool.get('entity')
            if not pool_entity:
                errors.append(
                    f"Definition '{def_key}': x-reservation.pool.entity is required "
                    f"(or declare transaction.ledgerDomain to resolve pool from x-ledger-entities)."
                )
            elif pool_entity not in defs:
                errors.append(
                    f"Definition '{def_key}': x-reservation.pool.entity '{pool_entity}' is not "
                    f"defined in the schema."
                )
        else:
            all_ledger_domains = schema.get('x-ledger-entities') or {}
            if ledger_domain_key not in all_ledger_domains:
                errors.append(
                    f"Definition '{def_key}': x-reservation.transaction.ledgerDomain "
                    f"'{ledger_domain_key}' is not declared in x-ledger-entities."
                )

        if mode == 'count':
            req = xres.get('request') or {}
            # Required pool fields for count mode
            for required_pool_key in ('quantityField', 'reservedField'):
                if not pool.get(required_pool_key):
                    errors.append(
                        f"Definition '{def_key}': x-reservation.pool.{required_pool_key} is required "
                        f"for count mode."
                    )
            if not req.get('quantityField'):
                errors.append(
                    f"Definition '{def_key}': x-reservation.request.quantityField is required "
                    f"for count mode."
                )
            # Required result fields for count mode
            if is_ledger_transaction:
                # strategy: ledger_transaction has no allocationEntity — the ledger
                # (inventory_transaction) IS the allocation record. It writes directly
                # to the line entity's bridge FK instead.
                if not result.get('lineTransactionableField'):
                    errors.append(
                        f"Definition '{def_key}': x-reservation.result.lineTransactionableField "
                        f"is required for count mode with strategy: ledger_transaction."
                    )
            else:
                alloc_entity = result.get('allocationEntity')
                if not alloc_entity:
                    errors.append(
                        f"Definition '{def_key}': x-reservation.result.allocationEntity is required "
                        f"for count mode."
                    )
                elif alloc_entity not in defs:
                    errors.append(
                        f"Definition '{def_key}': x-reservation.result.allocationEntity '{alloc_entity}' "
                        f"is not defined in the schema."
                    )
            if not result.get('parentField'):
                errors.append(
                    f"Definition '{def_key}': x-reservation.result.parentField is required "
                    f"for count mode."
                )
            # Mode × lines matrix (count)
            if lines:
                # (D) count + lines specified → result.lineField required
                # (ledger_transaction strategy uses lineTransactionableField instead,
                # already validated above)
                if not is_ledger_transaction and not result.get('lineField'):
                    errors.append(
                        f"Definition '{def_key}': x-reservation.result.lineField is required "
                        f"for count mode with 'lines'."
                    )
            else:
                # (C) count + lines omitted → request.quantityField must exist on the entity
                req_qty_field = req.get('quantityField')
                entity_props  = defn.get('properties', {})
                if req_qty_field and req_qty_field not in entity_props:
                    errors.append(
                        f"Definition '{def_key}': x-reservation.request.quantityField "
                        f"'{req_qty_field}' does not exist on entity '{def_key}' properties "
                        f"(count mode without lines: the quantity must be a field on the "
                        f"request entity itself)."
                    )

        elif mode == 'item':
            # Mode × lines matrix (item)
            if lines:
                # (B) item + lines specified → reject (Phase 2 reserved)
                errors.append(
                    f"Definition '{def_key}': x-reservation: item mode with 'lines' is "
                    f"reserved for Phase 2."
                )
            else:
                # (A) item + lines omitted → result.allocatedField required
                if not result.get('allocatedField'):
                    errors.append(
                        f"Definition '{def_key}': x-reservation.result.allocatedField is "
                        f"required for item mode without lines."
                    )

            # Overlap mode specific validations
            _item_policy = xres.get('policy') or {}
            _avail_src = _item_policy.get('availabilitySource')
            if _avail_src == 'overlap':
                _req = xres.get('request') or {}
                _criteria = _req.get('criteria') or {}
                _has_daterange = (
                    'dateRange' in _req or 'dateRange' in _criteria
                )
                if not _has_daterange:
                    errors.append(
                        f"Definition '{def_key}': x-reservation.policy.availabilitySource "
                        f"'overlap' requires x-reservation.request.criteria.dateRange to be set."
                    )
                # excludePoolStatuses must be a list of integers
                _excl = _item_policy.get('excludePoolStatuses')
                if _excl is not None:
                    if not isinstance(_excl, list):
                        errors.append(
                            f"Definition '{def_key}': x-reservation.policy.excludePoolStatuses "
                            f"must be a list of integers."
                        )
                    else:
                        for _v in _excl:
                            if not isinstance(_v, int):
                                errors.append(
                                    f"Definition '{def_key}': x-reservation.policy.excludePoolStatuses "
                                    f"values must be integers, got {_v!r}."
                                )

        # lines dict format: validate entity/field existence
        if isinstance(lines, dict):
            lines_entity_name = lines.get('entity')
            lines_field_name  = lines.get('field')
            if lines_entity_name:
                if lines_entity_name not in defs:
                    errors.append(
                        f"Definition '{def_key}': x-reservation.lines.entity "
                        f"'{lines_entity_name}' is not defined in the schema."
                    )
                elif lines_field_name:
                    lines_entity_props = get_entity_properties(lines_entity_name, schema)
                    if lines_field_name not in lines_entity_props:
                        errors.append(
                            f"Definition '{def_key}': x-reservation.lines.field "
                            f"'{lines_field_name}' does not exist on entity "
                            f"'{lines_entity_name}'."
                        )

    # -----------------------------------------------------------------------
    # 6. x-display list primary field — declared + non-nullable + labelField
    # -----------------------------------------------------------------------
    for entity in entities:
        model     = entity['model']
        model_def = defs.get(f'__{model}', defs.get(model, {}))
        props     = get_entity_properties(model, schema)
        req_set   = get_entity_required(model, schema)

        xdisplay = model_def.get('x-display') or {}
        if isinstance(xdisplay, list):
            table = xdisplay
        elif isinstance(xdisplay, dict):
            table = xdisplay.get('table') or []
        else:
            continue

        # Same "has a list view" test generate.py applies before writing the
        # list page: the list flag is on AND (no x-display at all OR an
        # x-display.table is declared). Chart-only x-display entities, entities
        # with `x-generate.list: false`, x-internal entities and child-only
        # entities (never returned by extract_entities) have no list view.
        if isinstance(xdisplay, list):
            has_table_decl = True
        elif isinstance(xdisplay, dict):
            has_table_decl = isinstance(xdisplay.get('table'), list)
        else:
            has_table_decl = False
        has_list_view = bool(entity.get('generate_config', {}).get('list', True)) and (
            not xdisplay or has_table_decl
        )

        # Locate the primary display field (first entry with primary: true)
        primary_field: str | None = None
        for item in table:
            if not isinstance(item, dict):
                continue
            for field_name, cfg in item.items():
                if isinstance(cfg, dict) and cfg.get('primary'):
                    primary_field = field_name
                    break
            if primary_field:
                break

        if primary_field is None:
            if has_list_view:
                _missing_primary_msg = (
                    f"Entity '{model}': has a list view but no x-display.table column "
                    f"with 'primary: true'. Declare an x-display.table column "
                    f"with 'primary: true'; it is the list link column and card title, "
                    f"and a column that is merely named 'name' does not stand in for it."
                )
                if _missing_primary_msg not in errors:
                    errors.append(_missing_primary_msg)
            continue

        fk_prop = f'{primary_field}_id'

        if fk_prop in props:
            # Primary field is a FK (e.g. primary='room_type' → fk_prop='room_type_id')
            if not field_always_has_value(fk_prop, props, req_set):
                errors.append(
                    f"Entity '{model}': list primary field '{primary_field}' must be "
                    f"required (non-nullable). '{fk_prop}' is optional or nullable — "
                    f"the list view primary column would render null/empty on rows "
                    f"where the FK is unset."
                )
                continue

            # Check labelField paths on the FK's x-relationship
            fk_rel     = (props[fk_prop].get('x-relationship') or {})
            target     = fk_rel.get('target')
            lf_raw     = fk_rel.get('labelField')

            if not target or target not in defs or not lf_raw:
                continue

            # Normalise labelField to a list (supports str and list[str])
            if isinstance(lf_raw, str):
                lf_paths = [lf_raw] if lf_raw else []
            elif isinstance(lf_raw, list):
                lf_paths = [p for p in lf_raw if isinstance(p, str) and p]
            else:
                lf_paths = []

            for lf_path in lf_paths:
                segments = lf_path.split('.')
                cursor   = target

                for i, seg in enumerate(segments):
                    cursor_props = get_entity_properties(cursor, schema)
                    cursor_req   = get_entity_required(cursor, schema)
                    is_last      = (i == len(segments) - 1)

                    if is_last:
                        if seg not in cursor_props:
                            break  # path error already caught by section 2c
                        if not field_always_has_value(seg, cursor_props, cursor_req):
                            errors.append(
                                f"Entity '{model}': list primary field '{primary_field}' "
                                f"labelField path '{lf_path}': final field '{seg}' on "
                                f"'{cursor}' must be required (non-nullable)."
                            )
                    else:
                        # Intermediate segment: resolve via {seg}_id FK
                        rel_fk     = f'{seg}_id'
                        rel_target = (
                            (cursor_props.get(rel_fk) or {})
                            .get('x-relationship', {})
                            .get('target')
                        )
                        if not rel_target or rel_target not in defs:
                            break
                        cursor = rel_target

        elif primary_field in props:
            # Primary field is a plain scalar (e.g. primary='name').
            # Issues #1484 / #1485: a date, date-time or time column is not a
            # supported primary. The DataGrid link cell renders the raw value
            # (no date formatting) and the generated specs expect a string
            # placeholder, so desktop, mobile and the specs disagree.
            _primary_format = (props.get(primary_field) or {}).get('format')
            if _primary_format in ('date', 'date-time', 'time'):
                errors.append(
                    f"Entity '{model}': list primary field '{primary_field}' has "
                    f"format '{_primary_format}'. A date, date-time or time column "
                    f"cannot be the x-display.table primary column (the list link "
                    f"and card title); mark a text, number or enum column, or a "
                    f"relation, with 'primary: true' instead and list "
                    f"'{primary_field}' as an ordinary column."
                )
            if not field_always_has_value(primary_field, props, req_set):
                errors.append(
                    f"Entity '{model}': list primary field '{primary_field}' must be "
                    f"required (non-nullable)."
                )

    # -----------------------------------------------------------------------
    # 6d. x-display.form field name validation (cmd_568): the declared
    # create/edit-form + detail-view display order. Every entry must name an
    # actual property on the model — fail-closed, since a typo would
    # silently drop that field from the rendered form/view/CSV export
    # (form_upsert_context/form_view_context/export_scalar_fields only
    # render/emit fields they can find in this list).
    # -----------------------------------------------------------------------
    for entity in entities:
        model     = entity['model']
        model_def = defs.get(f'__{model}', defs.get(model, {}))
        props     = get_entity_properties(model, schema)

        xdisplay = model_def.get('x-display') or {}
        if not isinstance(xdisplay, dict):
            continue
        form_order = xdisplay.get('form')
        if form_order is None:
            continue
        if not isinstance(form_order, list) or not all(isinstance(f, str) for f in form_order):
            errors.append(
                f"Entity '{model}': x-display.form must be a list of field name "
                f"strings, got {type(form_order).__name__}."
            )
            continue
        for field_name in form_order:
            if field_name not in props:
                errors.append(
                    f"Entity '{model}': x-display.form references field "
                    f"'{field_name}' but that field does not exist on the model. "
                    f"Fix the field name or remove it from x-display.form."
                )

    # -----------------------------------------------------------------------
    # 7. x-internal entity validation
    # -----------------------------------------------------------------------
    _REQUIRED_INTERNAL_KEYS = ('page', 'embed', 'api')
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        x_internal = defn.get('x-internal')
        if x_internal is None:
            continue
        if not isinstance(x_internal, dict):
            errors.append(
                f"Definition '{def_key}': x-internal must be a mapping with "
                f"keys page, embed, api."
            )
            continue
        for key in _REQUIRED_INTERNAL_KEYS:
            if key not in x_internal:
                errors.append(
                    f"Definition '{def_key}': x-internal is missing required key '{key}'. "
                    f"Expected keys: page, embed, api."
                )

        # Enum bounds: maximum - minimum + 1 must equal len(enum labels)
        for prop_name, prop_def in defn.get('properties', {}).items():
            if prop_def.get('type') != 'integer':
                continue
            enum_vals = prop_def.get('enum')
            if not isinstance(enum_vals, list):
                continue
            minimum = prop_def.get('minimum')
            maximum = prop_def.get('maximum')
            if minimum is None or maximum is None:
                continue
            expected_count = maximum - minimum + 1
            if len(enum_vals) != expected_count:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"integer enum labels count ({len(enum_vals)}) does not match "
                    f"minimum/maximum range ({minimum}..{maximum} = {expected_count} values). "
                    f"Adjust enum labels or minimum/maximum to match."
                )

    # -----------------------------------------------------------------------
    # 7b. x-internal is an entity-level key only — reject field-level misuse
    # -----------------------------------------------------------------------
    # `x-internal` (schema-yaml-configuration.md §4.5) marks an ENTITY as
    # excluded from pages/embedding. Every generator reference reads it off
    # an entity definition (generate_types.py:123 "Skip x-internal
    # entities", :322; the entity check above at :1218), never off a
    # property. Declaring it under `fields: {<col>: {x-internal: true}}`
    # (the entity-level key mistakenly written on a field, e.g. as a
    # workaround for an unrelated template gap) is therefore silently
    # accepted and silently does nothing — no exclusion happens for that
    # field, and nothing else rejects it either (fail-open, cmd_903). This
    # loop is deliberately NOT gated on the entity itself having a (correct)
    # entity-level `x-internal` — the erroneous case by definition lacks one.
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        for prop_name, prop_def in defn.get('properties', {}).items():
            if not isinstance(prop_def, dict):
                continue
            if 'x-internal' in prop_def:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-internal is an entity-level key (schema-yaml-"
                    f"configuration.md §4.5), not a field-level one — the "
                    f"generator never reads x-internal off a property, so "
                    f"this is silently ignored at generation time. Remove "
                    f"it from this field; if the intent is to exclude an "
                    f"entire entity from pages/embedding, declare "
                    f"x-internal (with page/embed/api keys) on that "
                    f"entity's own definition instead."
                )

    # -----------------------------------------------------------------------
    # 6. x-bridge validation (schema-yaml-configuration.md §7.6): the child is
    #    part of each listed parent -- no screens or routes of its own, no
    #    organization -- and is reached only through its bridge row.
    # -----------------------------------------------------------------------
    _bridge_owner: dict[str, str] = {}
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        x_bridge = defn.get('x-bridge')
        if x_bridge is None:
            continue
        child = def_key[2:] if def_key.startswith('__') else def_key
        if not isinstance(x_bridge, dict):
            errors.append(
                f"Definition '{def_key}': x-bridge must be a mapping "
                f"{{name: <bridge>, parents: [<entity>, ...]}}; got {type(x_bridge).__name__}."
            )
            continue
        _legacy = sorted(set(x_bridge) & {'child', 'parentCardinality'})
        _unknown = sorted(set(x_bridge) - {'name', 'parents', 'child', 'parentCardinality'})
        if _legacy:
            errors.append(
                f"Definition '{def_key}': x-bridge keys {_legacy} are no longer used: an x-bridge "
                f"child is shown and written only as part of its parents, so it has no parent "
                f"picker. Declare only {{name: <bridge>, parents: [<entity>, ...]}} (§7.6)."
            )
        if _unknown:
            errors.append(f"Definition '{def_key}': unknown x-bridge keys {_unknown}.")
        bridge_name = x_bridge.get('name')
        parents = x_bridge.get('parents')
        if not isinstance(bridge_name, str) or not bridge_name:
            errors.append(f"Definition '{def_key}': x-bridge requires 'name' (the bridge model).")
            continue
        if bridge_name in _bridge_owner:
            errors.append(
                f"Definition '{def_key}': x-bridge name '{bridge_name}' is already the bridge of "
                f"'{_bridge_owner[bridge_name]}'; each bridge holds one child entity."
            )
        _bridge_owner[bridge_name] = child
        if not isinstance(parents, list) or not parents:
            errors.append(
                f"Definition '{def_key}': x-bridge 'parents' must be a non-empty list of entity names."
            )
            parents = []
        for i, p_entry in enumerate(parents):
            if not isinstance(p_entry, str):
                errors.append(
                    f"Definition '{def_key}': x-bridge parents[{i}] must be an entity name; got "
                    f"{type(p_entry).__name__}. The role/target/labelField form is no longer used (§7.6)."
                )
                continue
            if p_entry == child:
                errors.append(f"Definition '{def_key}': x-bridge parents[{i}] is the child itself.")
            elif p_entry not in defs and f'__{p_entry}' not in defs:
                errors.append(
                    f"Definition '{def_key}': x-bridge parents[{i}] '{p_entry}' not found in definitions."
                )
        # The bridge definition: like commentable, an internal entity whose one
        # array property holds the child.
        _bridge_defs = [defs[k] for k in (bridge_name, f'__{bridge_name}') if isinstance(defs.get(k), dict)]
        if not _bridge_defs:
            errors.append(
                f"Definition '{def_key}': x-bridge name '{bridge_name}' not found in definitions. "
                f"Add a '{bridge_name}' definition with x-generate all false and an array property "
                f"of '{child}' (the commentable.comments shape)."
            )
        elif bridge_child_property(bridge_name, child, schema) is None:
            errors.append(
                f"Definition '{def_key}': the '{bridge_name}' definition has no array property whose "
                f"items are '{child}'. Declare one (e.g. `{child}s: {{type: array, items: {{$ref: "
                f"'#/definitions/{child}'}}}}`), matching the list relation of the Prisma model."
            )
        else:
            _bgen = next((d.get('x-generate') for d in _bridge_defs if d.get('x-generate')), None)
            if not isinstance(_bgen, dict) or not all(
                _bgen.get(f) is False for f in ('list', 'view', 'new', 'edit', 'delete', 'api')
            ):
                errors.append(
                    f"Definition '{def_key}': the bridge definition '{bridge_name}' must set "
                    f"x-generate list/view/new/edit/delete/api all false (it is internal)."
                )
        # The child: no screens or routes, no organization, a plain bridge column.
        _child_gen = (defs.get(child) or {}).get('x-generate') or defn.get('x-generate')
        if isinstance(_child_gen, dict) and not all(
            _child_gen.get(f) is False for f in ('list', 'view', 'new', 'edit', 'delete', 'api')
        ):
            errors.append(
                f"Definition '{def_key}': an x-bridge child has no screens or routes of its own; "
                f"remove its x-generate (or set list/view/new/edit/delete/api all false). Its rows "
                f"are shown and written on the parents' screens."
            )
        _child_props = defn.get('properties') or {}
        if 'organization_id' in _child_props:
            errors.append(
                f"Definition '{def_key}': an x-bridge child has no organization; access follows the "
                f"parent's organization. Remove organization_id."
            )
        _bfk = f'{bridge_name}_id'
        if _bfk not in _child_props:
            errors.append(
                f"Definition '{def_key}': an x-bridge child needs the column '{_bfk}' (the bridge FK)."
            )
        elif isinstance(_child_props[_bfk], dict) and _child_props[_bfk].get('x-relationship'):
            errors.append(
                f"Definition '{def_key}': '{_bfk}' must not carry x-relationship; it is the link to "
                f"the bridge, set by the parent's write, not a column the user chooses."
            )
        for other_key, other_def in defs.items():
            if other_key in (bridge_name, f'__{bridge_name}') or not isinstance(other_def, dict):
                continue
            for prop_name, prop in (other_def.get('properties') or {}).items():
                if (
                    isinstance(prop, dict) and prop.get('type') == 'array'
                    and ((prop.get('items') or {}).get('$ref') or '').split('/')[-1] == child
                ):
                    errors.append(
                        f"Definition '{other_key}', property '{prop_name}': '{child}' is an x-bridge "
                        f"child, reached only through its bridge '{bridge_name}'. Remove this property; "
                        f"list '{other_key}' under x-bridge.parents instead."
                    )

    # -----------------------------------------------------------------------
    # 8. x-pii field annotation validation
    # -----------------------------------------------------------------------
    _VALID_PII_VALUES = {'direct', 'indirect', 'sensitive', 'none'}
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        props = defn.get('properties', {})
        for prop_name, prop_def in props.items():
            if not isinstance(prop_def, dict):
                continue
            pii_val = prop_def.get('x-pii')
            if pii_val is not None and pii_val not in _VALID_PII_VALUES:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-pii value '{pii_val}' is not valid.  "
                    f"Allowed values: {sorted(_VALID_PII_VALUES)}."
                )

    # -----------------------------------------------------------------------
    # 8b. x-trigram-filter column annotation validation
    #     (opt-in trigram GIN index + list panel search box)
    # -----------------------------------------------------------------------
    # A column-level boolean declared under `fields:` of the user schema. It
    # drives index DDL, so a declaration that cannot take effect (wrong type,
    # a non-text column) is an error rather than a
    # silent no-op. Like the other column annotations, it is read from the
    # column wherever the merged schema carries it; no location check.
    for def_key, defn in defs.items():
        if not isinstance(defn, dict):
            continue
        for prop_name, prop_def in _own_properties(defn).items():
            if not isinstance(prop_def, dict) or 'x-trigram-filter' not in prop_def:
                continue
            trigram_val = prop_def['x-trigram-filter']
            if not isinstance(trigram_val, bool):
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-trigram-filter must be a boolean; got "
                    f"{type(trigram_val).__name__}."
                )
            elif trigram_val and not is_text_column_prop(prop_name, prop_def):
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-trigram-filter: true requires a text column "
                    f"(a string column that is not an id, foreign key, enum, "
                    f"date/time/uri, Decimal or write-only column)."
                )

    # -----------------------------------------------------------------------
    # 9. x-gdpr-mode annotation validation (model-level and field-level)
    # -----------------------------------------------------------------------
    _VALID_GDPR_MODE_VALUES = {'internal', 'consumer', 'both'}
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        gdpr_mode_val = defn.get('x-gdpr-mode')
        if gdpr_mode_val is not None and gdpr_mode_val not in _VALID_GDPR_MODE_VALUES:
            errors.append(
                f"Definition '{def_key}': "
                f"x-gdpr-mode value '{gdpr_mode_val}' is not valid. "
                f"Allowed values: {sorted(_VALID_GDPR_MODE_VALUES)}."
            )
        props = defn.get('properties', {})
        for prop_name, prop_def in props.items():
            if not isinstance(prop_def, dict):
                continue
            gdpr_mode_field_val = prop_def.get('x-gdpr-mode')
            if gdpr_mode_field_val is not None and gdpr_mode_field_val not in _VALID_GDPR_MODE_VALUES:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-gdpr-mode value '{gdpr_mode_field_val}' is not valid. "
                    f"Allowed values: {sorted(_VALID_GDPR_MODE_VALUES)}."
                )

    # -----------------------------------------------------------------------
    # 10. x-import-key visibility contract (IA-8 / E_IMPORT_KEY_INVISIBLE,
    #     cmd_394 §8 DP-1a)
    # -----------------------------------------------------------------------
    # For every entity that carries x-import-key:
    #   • direct fields (e.g. "name") must exist in the entity's properties
    #     AND must actually be visible in the exported CSV
    #     (export_scalar_fields, including the DP-1 view-visible UNION).
    #   • dotted-FK fields (e.g. "role.name") must reference an existing target
    #     entity that has the lookup field in its own properties, AND the FK's
    #     own labelField must equal that field as a plain string (not a
    #     composite list) so the value actually appears as an export display
    #     column (DP-2 naming: '{relation}_{labelField}').
    # A key that fails this check means KEY_COLUMNS will include a column not
    # present in the exported CSV — api_import_route.ts.jinja2 rejects EVERY
    # row with 400 MISSING_COLUMN before any row is processed (cmd_394 §9c).
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        _import_key_raw = defn.get('x-import-key', [])
        if not _import_key_raw:
            continue
        if isinstance(_import_key_raw, str):
            _import_key_raw = [_import_key_raw]
        _entity_props = defn.get('properties', {})
        _export_scalars, _fk_display = _compute_export_visibility(def_key, defn, defs)
        for _raw_key in _import_key_raw:
            if '.' in _raw_key:
                # Dotted FK: e.g. "approver_role.name" → the entity to look up is
                # the FK property's x-relationship.target, NOT the dotted-key
                # prefix itself (DP-2a, cmd_394 §12).  These diverge whenever the
                # FK uses an aliased property name — e.g. approver_role_id targets
                # entity 'role', not a (nonexistent) 'approver_role' entity.
                _fk_prefix, _fk_field = _raw_key.split('.', 1)
                _fk_col = f'{_fk_prefix}_id'
                _fk_prop = _entity_props.get(_fk_col)
                if _fk_prop is None:
                    errors.append(
                        f"Definition '{def_key}': x-import-key '{_raw_key}' expects "
                        f"a FK property '{_fk_col}' which does not exist on this "
                        f"entity.  Correct the key prefix or add the '{_fk_col}' "
                        f"property."
                    )
                    continue
                _fk_target = _fk_prop.get('x-relationship', {}).get('target', _fk_prefix)
                if _fk_target not in defs:
                    errors.append(
                        f"Definition '{def_key}': x-import-key '{_raw_key}' resolves "
                        f"(via '{_fk_col}'.x-relationship.target) to entity "
                        f"'{_fk_target}' which is not defined in the schema.  Add a "
                        f"'{_fk_target}' definition or correct the key."
                    )
                    continue
                # get_entity_properties resolves raw (__x) vs view (x) property
                # location correctly, unlike a direct defs[_fk_target]['properties']
                # lookup — required when _fk_target is a bare view entity name.
                if _fk_field not in get_entity_properties(_fk_target, schema):
                    errors.append(
                        f"Definition '{def_key}': x-import-key '{_raw_key}': field "
                        f"'{_fk_field}' does not exist on entity '{_fk_target}' "
                        f"(resolved via '{_fk_col}'.x-relationship.target).  The "
                        f"dotted-FK lookup would fail at import time."
                    )
                    continue
                _display_col = f'{_fk_prefix}_{_fk_field}'
                if _display_col not in _fk_display:
                    errors.append(
                        f"Definition '{def_key}': x-import-key '{_raw_key}' "
                        f"(E_IMPORT_KEY_INVISIBLE) is not present in the exported "
                        f"CSV columns for '{def_key}_detail'.  The FK property "
                        f"'{_fk_col}' must have labelField='{_fk_field}' (a plain "
                        f"string, not a composite list) for '{_display_col}' to "
                        f"appear as an export display column.  Consequence: the "
                        f"import route will reject every CSV row with "
                        f"MISSING_COLUMN."
                    )
            else:
                # Direct field: must exist in entity's properties AND be
                # visible in the exported CSV.
                if _raw_key not in _entity_props:
                    errors.append(
                        f"Definition '{def_key}': x-import-key field '{_raw_key}' "
                        f"does not exist in the entity's properties.  "
                        f"Add it to the schema or remove it from x-import-key."
                    )
                elif _raw_key not in _export_scalars:
                    errors.append(
                        f"Definition '{def_key}': x-import-key field '{_raw_key}' "
                        f"(E_IMPORT_KEY_INVISIBLE) is not present in the exported "
                        f"CSV columns for '{def_key}_detail'.  Either it is a "
                        f"system/FK column (always excluded) or it is missing from "
                        f"x-generate.fields (the view-visible allowlist).  "
                        f"Consequence: the import route will reject every CSV row "
                        f"with MISSING_COLUMN.  Use a natural-key field that is "
                        f"already visible in the view, or add it to "
                        f"x-generate.fields."
                    )

    # -----------------------------------------------------------------------
    # 11. Composite x-import-key referenced via a single-field labelField
    #     (E_COMPOSITE_KEY_AMBIGUOUS_LABEL, cmd_394 §5/§13 — fail-loud only;
    #     a full composite-key roundtrip redesign is out of scope for this
    #     schema check and is tracked as a separate follow-up cmd)
    # -----------------------------------------------------------------------
    # When a target entity T has a COMPOSITE natural key (x-import-key with
    # 2+ parts), any FK relation elsewhere that displays T via a single-field
    # labelField cannot uniquely identify a T row from the exported CSV
    # alone — multiple T rows can share that one labelField value while
    # differing in the other key parts (e.g. approval_flow keyed on
    # [entity_name, approver_role.name, requestor_role.name] but referenced
    # via labelField: entity_name alone — several approval_flow rows can
    # share the same entity_name). The roundtrip silently degrades to
    # "matches whichever row comes first" instead of failing loudly, so we
    # surface it here instead.
    for _target_key, _target_defn in defs.items():
        if not _SNAKE_CASE.match(_target_key):
            continue
        _target_import_key = _target_defn.get('x-import-key') or []
        if isinstance(_target_import_key, str):
            _target_import_key = [_target_import_key]
        if len(_target_import_key) < 2:
            continue  # not composite
        _non_dotted_key_parts = {k for k in _target_import_key if '.' not in k}
        if not _non_dotted_key_parts:
            continue
        for _ref_key, _ref_defn in defs.items():
            if not _SNAKE_CASE.match(_ref_key) or _ref_key == _target_key:
                continue
            for _rel in get_parent_relationships(_ref_defn):
                if _rel['target'] != _target_key:
                    continue
                _label = _rel['label_field']
                if isinstance(_label, str) and _label in _non_dotted_key_parts:
                    errors.append(
                        f"Definition '{_ref_key}', property '{_rel['prop_name']}' "
                        f"(E_COMPOSITE_KEY_AMBIGUOUS_LABEL): labelField "
                        f"'{_label}' displays only one part of target "
                        f"'{_target_key}''s composite x-import-key "
                        f"{_target_import_key}.  Multiple '{_target_key}' rows "
                        f"can share the same '{_label}' value, so CSV "
                        f"export/import cannot uniquely identify a row through "
                        f"this FK display column — the roundtrip is provably "
                        f"ambiguous.  A composite-key roundtrip redesign is "
                        f"required to fix this properly and is out of scope "
                        f"here (cmd_394 §13); for now, treat '{_target_key}' as "
                        f"export/UI-reference only through this relation, or "
                        f"pick a labelField that is independently unique."
                    )

    # -----------------------------------------------------------------------
    # 12. Contradictory import configuration (E_IMPORT_KEY_NOT_ELIGIBLE,
    #     cmd_426): a base entity that declares x-import-key with the import
    #     route left on (x-generate.import: true, the default) must actually
    #     be reachable as a primary, create-or-edit-able entity — otherwise
    #     x-import-key advertises an import path that build_context.py's
    #     import_eligible gate (§ "Import eligibility — SINGLE PLACE",
    #     cmd_328/330) silently disables, and nothing ever tells the schema
    #     author why.
    #
    #     Structural condition mirrored 1:1 from build_context.py's
    #     import_eligible formula (no entity names hardcoded — this walks
    #     every base model definition uniformly):
    #       has_import_key AND import_flag(default True) AND
    #       NOT(is_primary_entity AND (can_create OR can_update))
    #
    #     The doc comment on x-import-key (top of this schema) already names
    #     the sanctioned way to keep x-import-key for export/dotted-FK-target
    #     purposes while opting out of the entity's own import route:
    #     x-generate.import: false. That case is intentionally NOT an error
    #     here — only entities where the import flag is (still) true but the
    #     structural precondition for import can never be met are rejected.
    # -----------------------------------------------------------------------
    _base_model_keys = {
        key for key, d in defs.items()
        if isinstance(d, dict)
        and not key.endswith('_detail') and not key.endswith('_input')
        and (d.get('properties') or {}).get('id') is not None
    }

    def _resolved_model_name(d: dict) -> str | None:
        """Mirrors generate_types.py's extract_entities() model-name resolution
        (allOf $ref → a base model), without that function's cross-entity
        child/m2m validation — this check only needs model identity."""
        for item in d.get('allOf', []) or []:
            ref = (item.get('$ref') or '').split('/')[-1]
            if ref in _base_model_keys:
                return ref
        return None

    for _model_key, _model_defn in defs.items():
        if not _SNAKE_CASE.match(_model_key) or _model_key not in _base_model_keys:
            continue
        _ik_raw = _model_defn.get('x-import-key') or []
        if not _ik_raw:
            continue

        # Find every definition generated *as this model* (parent == model —
        # i.e. `_model_key` itself or `{_model_key}_detail`, not an aliased
        # entity like 'setting' → 'user'), and collect whichever x-generate
        # block actually governs it (own block, else the base model's block —
        # same fallback chain as extract_entities()).
        _primary_gen_cfgs = []
        for _k, _d in defs.items():
            if not isinstance(_d, dict):
                continue
            _resolved = _resolved_model_name(_d)
            if _resolved is None and _k in _base_model_keys:
                _resolved = _k
            if _resolved != _model_key:
                continue
            _entity_name = _k[:-len('_detail')] if _k.endswith('_detail') else _k
            # _entity_name is never '__'-prefixed (only a '_detail' suffix is
            # ever stripped above), but _resolved is a base_model_keys entry —
            # '__'-prefixed under Stage 4 (cmd406-409). Strip that prefix
            # before comparing, or every Stage-4 primary view (e.g. 'user'
            # resolving to '__user') would wrongly be treated as an alias.
            _resolved_bare = _resolved[2:] if _resolved.startswith('__') else _resolved
            if _entity_name != _resolved_bare:
                continue  # alias entity (parent != model) — never import-eligible
            _gen_cfg = (
                _d.get('x-generate')
                or (_k.endswith('_detail') and defs.get(_resolved, {}).get('x-generate'))
                or (_k in _base_model_keys and defs.get(_k, {}).get('x-generate'))
            )
            if _gen_cfg:
                _primary_gen_cfgs.append(_gen_cfg)

        _eligible = any(
            (cfg.get('import', True) is not False)
            and (cfg.get('new', True) is not False or cfg.get('edit', True) is not False)
            for cfg in _primary_gen_cfgs
        )
        if _eligible:
            continue
        _import_explicitly_off = bool(_primary_gen_cfgs) and all(
            cfg.get('import', True) is False for cfg in _primary_gen_cfgs
        )
        if _import_explicitly_off:
            continue  # sanctioned export/dotted-FK-target-only opt-out

        if not _primary_gen_cfgs:
            _reason = (
                f"'{_model_key}' is never generated as a primary entity of its "
                f"own model (no '{_model_key}' or '{_model_key}_detail' "
                f"definition carries an x-generate block) — there is no create "
                f"or edit route to receive imported rows"
            )
        else:
            _reason = (
                f"'{_model_key}'s primary x-generate configuration has both "
                f"'new' and 'edit' disabled — there is no create or edit route "
                f"to receive imported rows"
            )
        _fix = (
            f"Fix by either (a) making '{_model_key}' a primary "
            f"create-or-edit-able entity (add/adjust a "
            f"'{_model_key}_detail' x-generate block with new: true or "
            f"edit: true), or (b) if x-import-key is only needed for CSV "
            f"export / as a dotted-FK natural-key target for other "
            f"entities, set x-generate.import: false on '{_model_key}' to "
            f"make the opt-out explicit."
        )
        errors.append(
            f"Definition '{_model_key}' (E_IMPORT_KEY_NOT_ELIGIBLE): declares "
            f"x-import-key {_ik_raw!r} with import left enabled (x-generate."
            f"import is not false), but {_reason}. {_fix}"
        )

    # -----------------------------------------------------------------------
    # 13. x-self-only schema rules
    # -----------------------------------------------------------------------
    # An entity declaring x-self-only ("only the record's creator can access
    # it" is a fixed, permission-independent invariant) must never let CSV
    # import set creator_id directly — the app layer always stamps it from
    # the session, never from user-supplied input (see
    # import_unimportable_columns in build_context.py). The companion check
    # — the underlying Prisma model must actually HAVE a creator_id column —
    # lives in validate_self_only_creator_id_columns() above: creator_id is
    # never listed in a definition's 'properties' (it's schema.prisma
    # boilerplate, not a JSON-schema property), so it can't be checked here.
    for _so_key, _so_defn in defs.items():
        if not isinstance(_so_defn, dict) or not _SNAKE_CASE.match(_so_key):
            continue
        _is_self_only, _ = get_self_only_flags(_so_defn)
        if not _is_self_only:
            continue
        _so_import_key = _so_defn.get('x-import-key') or []
        if 'creator_id' in _so_import_key:
            errors.append(
                f"Definition '{_so_key}': x-self-only entity cannot list "
                f"'creator_id' in x-import-key — it must never be settable "
                f"from user-supplied CSV input, only stamped from the "
                f"session (see import_unimportable_columns)."
            )

    # -----------------------------------------------------------------------
    # 9. nativeEnum member naming convention (cmd_493)
    # -----------------------------------------------------------------------
    # Prisma `enum` block member names must be lowercase snake_case (e.g.
    # 'terminal_rejected', not 'TerminalRejected' or 'terminalRejected').
    # Scoped to nativeEnum fields only (_prisma_native_enum_type set by
    # schema_deriver.py) -- int-enum `enum:` lists are human-readable UI
    # labels, not Prisma identifier names, and are out of scope here.
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        for prop_name, prop_def in defn.get('properties', {}).items():
            native_type = prop_def.get('_prisma_native_enum_type')
            enum_vals = prop_def.get('enum')
            if not native_type or not isinstance(enum_vals, list):
                continue
            for v in enum_vals:
                if not isinstance(v, str) or not _ENUM_MEMBER_NAME.match(v):
                    errors.append(
                        f"Definition '{def_key}', property '{prop_name}' "
                        f"(nativeEnum '{native_type}'): member '{v}' violates "
                        f"the lowercase snake_case naming convention "
                        f"(pattern: {_ENUM_MEMBER_NAME.pattern}). "
                        f"See docs/knowledge/enum-member-naming.md."
                    )

    # -----------------------------------------------------------------------
    # 10. x-approval.{on_approved,on_rejected}.set_fields must be a mapping
    # -----------------------------------------------------------------------
    # _resolve_set_fields() (generate.py) iterates `raw.items()` -- a mapping
    # is the only form it accepts. A list-of-{field, value} entries (the form
    # once shown, in error, by docs/knowledge/appendix/approval-flow.md §16.9,
    # cmd_544) raises an uninformative AttributeError deep inside generate()
    # instead of failing here with the offending entity and key named.
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        x_approval = approval_key.get(defn)
        if not x_approval:
            continue
        for stage in ('on_approved', 'on_rejected'):
            stage_cfg = x_approval.get(stage)
            if not isinstance(stage_cfg, dict):
                continue
            set_fields = stage_cfg.get('set_fields')
            if set_fields is None or isinstance(set_fields, dict):
                continue
            # If it's the list-of-{field, value} form, name the specific
            # field keys found so the user can see exactly what to fold into
            # the mapping — not just "it's the wrong type".
            found_fields = [
                entry.get('field') for entry in set_fields
                if isinstance(set_fields, list) and isinstance(entry, dict) and 'field' in entry
            ] if isinstance(set_fields, list) else []
            fields_note = (
                f" Field key(s) found: {found_fields}." if found_fields else ""
            )
            errors.append(
                f"Definition '{def_key}': x-approval.{stage}.set_fields must be a "
                f"mapping of field_name: value (got {type(set_fields).__name__})."
                f"{fields_note} Write it as:\n"
                f"      set_fields:\n"
                f"        <field_name>: <value>\n"
                f"    not as a list of {{field, value}} entries."
            )

    # -----------------------------------------------------------------------
    # 11. x-write-locked-values: field existence + enum membership
    # -----------------------------------------------------------------------
    # derive_write_locked_values() (helpers/schema_helpers.py) trusts every
    # declared value at generate time -- a typo'd field name or a value not
    # in that field's enum would otherwise silently produce dead template
    # code (a locked value that can never be submitted anyway) instead of
    # failing here with the offending entity and key named.
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        x_write_locked = defn.get('x-write-locked-values')
        if not x_write_locked:
            continue
        if not isinstance(x_write_locked, dict):
            errors.append(
                f"Definition '{def_key}': x-write-locked-values must be a "
                f"mapping of field_name: [value, ...] "
                f"(got {type(x_write_locked).__name__})."
            )
            continue
        # get_entity_properties() (allOf-merge aware), not a plain
        # `defn.get('properties', {})` -- a proxy view declaring
        # x-write-locked-values on itself (cmd_1032) has no top-level
        # `properties` key of its own; the field it names lives on the raw
        # entity its allOf $ref chain resolves to, same raw/view gap the
        # embedded-child-array check above this function works around.
        props = get_entity_properties(def_key, schema)
        for field, values in x_write_locked.items():
            if field not in props:
                errors.append(
                    f"Definition '{def_key}': x-write-locked-values references "
                    f"field '{field}' which does not exist in properties."
                )
                continue
            if not isinstance(values, list):
                errors.append(
                    f"Definition '{def_key}': x-write-locked-values.{field} "
                    f"must be a list (got {type(values).__name__})."
                )
                continue
            prop_def = props[field]
            enum_vals = prop_def.get('enum')
            if enum_vals is None:
                errors.append(
                    f"Definition '{def_key}': x-write-locked-values.{field} "
                    f"declares locked values but field '{field}' has no enum. "
                    f"Only enum fields are supported."
                )
                continue
            actual_type = prop_def.get('type')
            if isinstance(actual_type, list):
                actual_type = next(
                    (t for t in actual_type if t != 'null'), None
                )
            is_int_enum = (
                actual_type in ('integer', 'number')
                and all(isinstance(v, str) for v in enum_vals)
            )
            for v in values:
                if is_int_enum:
                    if not any(
                        str(lbl).lower() == str(v).lower()
                        for lbl in enum_vals
                    ):
                        errors.append(
                            f"Definition '{def_key}': "
                            f"x-write-locked-values.{field} value {v!r} "
                            f"does not match any label in enum {enum_vals}."
                        )
                else:
                    if v not in enum_vals:
                        errors.append(
                            f"Definition '{def_key}': "
                            f"x-write-locked-values.{field} value {v!r} "
                            f"is not in enum {enum_vals}."
                        )

    # -----------------------------------------------------------------------
    # 11a. x-write-locked-values vs. submit_on/on_withdrawn/non-terminal
    #      on_rejected collision (cmd_1022)
    # -----------------------------------------------------------------------
    # A value that x-write-locked-values marks as system-only, but that
    # submit_on/on_withdrawn/a non-terminal on_rejected also names as a
    # value a USER transition writes, is almost certainly a typo -- it
    # would make submitting, withdrawing, or (non-terminally) rejecting
    # impossible. A *terminal* on_rejected value is deliberately exempt:
    # freezing a terminal rejection's own value is the intended use case
    # (cmd_1022 acceptance criteria (2)), not a collision. Kept as an
    # independent loop rather than folded into section 11 above -- section
    # 11 is a structural check (field existence / enum membership), this is
    # a semantic collision check between two different x-approval-adjacent
    # declarations, and the two responsibilities are kept separate.
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        x_write_locked = defn.get('x-write-locked-values')
        if not x_write_locked or not isinstance(x_write_locked, dict):
            continue  # malformed shape already reported by section 11 above
        # x-approval lives on the entity's own raw backing model, not
        # necessarily on `defn` itself (cmd_1032): a proxy view may now
        # declare x-write-locked-values on itself, and its own `defn`
        # never carries x-approval (that key lives only on the raw
        # '__'-prefixed entity -- same resolution
        # validate_submit_on_default_matches_prisma() above already uses).
        # Reading `defn.get('x-approval')` directly here would find an
        # empty dict for such a view and silently let every collision
        # through instead of catching it.
        _model_name = _resolve_backing_model_name(def_key, defs)
        _raw_entry = defs.get(f'__{_model_name}') or defs.get(_model_name) or {}
        x_approval = approval_key.get_or_empty(_raw_entry)
        submit_on_raw = x_approval.get('submit_on') or {}
        on_withdrawn_sf = (x_approval.get('on_withdrawn') or {}).get('set_fields') or {}
        on_rejected_block = x_approval.get('on_rejected') or {}
        on_rejected_terminal = bool(on_rejected_block.get('terminal'))
        on_rejected_sf = {} if on_rejected_terminal else (on_rejected_block.get('set_fields') or {})
        for field, values in x_write_locked.items():
            if not isinstance(values, list):
                continue  # already reported by section 11 above
            collision_sources = []
            if submit_on_raw.get(field) in values:
                collision_sources.append(f"submit_on={submit_on_raw.get(field)!r}")
            if on_withdrawn_sf.get(field) in values:
                collision_sources.append(f"on_withdrawn={on_withdrawn_sf.get(field)!r}")
            if on_rejected_sf.get(field) in values:
                collision_sources.append(
                    f"on_rejected={on_rejected_sf.get(field)!r} (non-terminal)")
            if collision_sources:
                errors.append(
                    f"Definition '{def_key}': x-write-locked-values.{field} "
                    f"locks a value also reachable via "
                    f"{', '.join(collision_sources)} -- a user could never "
                    f"submit, withdraw, or non-terminally reject this "
                    f"entity. This is almost certainly a typo; remove the "
                    f"value from x-write-locked-values or correct the "
                    f"submit_on/on_withdrawn/on_rejected declaration."
                )

    # -----------------------------------------------------------------------
    # 14. x-relationship.searchField retired (cmd_552)
    # -----------------------------------------------------------------------
    # searchField used to opt an FK into cross-relation substring search
    # independently of labelField, which let the two drift apart (a field
    # shown on screen that differs from the field actually searched).
    # derive_searchable_relation_fields() (schema_helpers.py) now derives
    # search eligibility from labelField itself, so a schema that still
    # declares searchField is stale config with no effect — silently
    # ignoring it would leave the author believing search still works.
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        for prop_name, prop_def in defn.get('properties', {}).items():
            if not isinstance(prop_def, dict):
                continue
            rel = prop_def.get('x-relationship')
            if isinstance(rel, dict) and 'searchField' in rel:
                errors.append(
                    f"Definition '{def_key}', property '{prop_name}': "
                    f"x-relationship.searchField is retired (cmd_552) and no "
                    f"longer read by the generator. Delete it — cross-relation "
                    f"substring search is now derived automatically from "
                    f"x-relationship.labelField (the same field already shown "
                    f"in the autocomplete label). If the field that used to be "
                    f"named in searchField differs from labelField, move it "
                    f"into labelField instead. See "
                    f"docs/knowledge/label-field-search-semantics.md."
                )

    # -----------------------------------------------------------------------
    # 15. x-scheduled-task entity-level validation (cmd_750 / subtask_741a)
    # -----------------------------------------------------------------------
    _scheduled_task_ids = {}
    # task_id -> (depends_on list, location string for error messages).
    # Populated by both the entity-level loop below and the bulk loop
    # (15.5); the graph itself (dangling reference / self-dependency /
    # cycle) is validated in 15.6, only after both loops have finished and
    # every task_id is known -- a `depends_on` may name a task declared
    # later in the schema than the one declaring it (cmd_1148).
    _scheduled_task_depends_on = {}
    for def_key, defn in defs.items():
        if not _SNAKE_CASE.match(def_key):
            continue
        xsched = defn.get('x-scheduled-task')
        if not xsched:
            continue
        if not isinstance(xsched, dict):
            errors.append(
                f"Definition '{def_key}': x-scheduled-task must be a mapping, got "
                f"{type(xsched).__name__}."
            )
            continue

        task_id = xsched.get('task_id')
        if not isinstance(task_id, str) or not task_id:
            errors.append(
                f"Definition '{def_key}': x-scheduled-task.task_id is required and must be "
                f"a non-empty string (it doubles as the registry key and the "
                f"/api/scheduled-tasks/[task] URL segment)."
            )
        else:
            prior_owner = _scheduled_task_ids.get(task_id)
            if prior_owner:
                errors.append(
                    f"Definition '{def_key}': x-scheduled-task.task_id {task_id!r} is also "
                    f"declared by '{prior_owner}' — task_id must be unique across the schema."
                )
            else:
                _scheduled_task_ids[task_id] = def_key

        handler = xsched.get('handler')
        if not isinstance(handler, str) or not re.match(r'^[A-Za-z_$][A-Za-z0-9_$]*$', handler):
            errors.append(
                f"Definition '{def_key}': x-scheduled-task.handler is required and must be "
                f"a valid TypeScript identifier (the exported function name in "
                f"service_scheduled_handler.ts), got {handler!r}."
            )

        # `interval` is optional (cmd_1208): a task without one is reached only
        # through `task:run-all` (nightly direct execution) and gets no
        # vercel.json `crons` entry. validate.py cannot verify that the
        # deployment actually runs task:run-all on a schedule -- see the
        # operational warning in docs/knowledge/scheduled-task-operations.md.
        # When present it must still be a non-empty cron string.
        interval = xsched.get('interval')
        if interval is not None and (not isinstance(interval, str) or not interval):
            errors.append(
                f"Definition '{def_key}': x-scheduled-task.interval, when present, must be "
                f"a non-empty cron expression string (5-field cron; generate.py writes it "
                f"verbatim into vercel.json's `crons` array, and task:run-all reads it as "
                f"'when this task is due'). Omit the key to schedule the task through "
                f"task:run-all only."
            )

        depends_on = xsched.get('depends_on')
        if depends_on is not None:
            if not isinstance(depends_on, list) or not all(
                isinstance(d, str) and d for d in depends_on
            ):
                errors.append(
                    f"Definition '{def_key}': x-scheduled-task.depends_on must be a "
                    f"list of non-empty task_id strings, got {depends_on!r}."
                )
            elif isinstance(task_id, str) and task_id:
                _scheduled_task_depends_on[task_id] = (
                    depends_on, f"Definition '{def_key}'"
                )

        xfilter = xsched.get('filter')
        if not isinstance(xfilter, dict) or not xfilter:
            errors.append(
                f"Definition '{def_key}': x-scheduled-task.filter is required and must be a "
                f"non-empty mapping — at least one of expires_at_before_now/status_in must "
                f"be set (an empty filter would select every row on every run)."
            )
            continue

        props = defn.get('properties', {})
        expires_at_before_now = xfilter.get('expires_at_before_now')
        if expires_at_before_now:
            if not isinstance(expires_at_before_now, bool):
                errors.append(
                    f"Definition '{def_key}': x-scheduled-task.filter.expires_at_before_now "
                    f"must be a boolean, got {type(expires_at_before_now).__name__}."
                )
            if 'expires_at' not in props:
                errors.append(
                    f"Definition '{def_key}': x-scheduled-task.filter.expires_at_before_now "
                    f"is set but the entity has no 'expires_at' property."
                )

        status_in = xfilter.get('status_in')
        if status_in is not None:
            if not isinstance(status_in, list) or not status_in or not all(isinstance(s, str) for s in status_in):
                errors.append(
                    f"Definition '{def_key}': x-scheduled-task.filter.status_in must be a "
                    f"non-empty list of strings, got {status_in!r}."
                )
            elif 'status' not in props:
                errors.append(
                    f"Definition '{def_key}': x-scheduled-task.filter.status_in is set but "
                    f"the entity has no 'status' property."
                )

        if not expires_at_before_now and not status_in:
            errors.append(
                f"Definition '{def_key}': x-scheduled-task.filter must set at least one of "
                f"expires_at_before_now/status_in (an empty filter would select every row "
                f"on every run)."
            )

    # -----------------------------------------------------------------------
    # 15.5. x-scheduled-tasks: top-level, entity-agnostic bulk validation
    #       (cmd_790)
    # -----------------------------------------------------------------------
    #
    # Entity-level x-scheduled-task (above) is a single-entity, filter-required
    # row scan -- it has no shape for an operation that spans many entities or
    # an entire table with no filter (e.g. a full demo-data reset). This
    # top-level, plural sibling key registers a task that isn't bound to any
    # entity's rows at all: generate.py calls its handler directly, once, per
    # run, with no row selection. It shares one task_id/registry-key namespace
    # with entity-level x-scheduled-task (`_scheduled_task_ids` below), since
    # both dispatch through the same TASK_REGISTRY and
    # /api/scheduled-tasks/[task] route.
    _bulk_scheduled_tasks = schema.get('x-scheduled-tasks')
    if _bulk_scheduled_tasks is not None:
        if not isinstance(_bulk_scheduled_tasks, list):
            errors.append(
                f"x-scheduled-tasks must be a list, got "
                f"{type(_bulk_scheduled_tasks).__name__}."
            )
            _bulk_scheduled_tasks = []

        _ALLOWED_BULK_SCHEDULED_TASK_KEYS = {'task_id', 'handler', 'interval', 'depends_on'}
        for i, item in enumerate(_bulk_scheduled_tasks):
            loc = f"x-scheduled-tasks[{i}]"
            if not isinstance(item, dict):
                errors.append(f"{loc}: must be a mapping, got {type(item).__name__}.")
                continue

            unknown_keys = set(item) - _ALLOWED_BULK_SCHEDULED_TASK_KEYS
            if unknown_keys:
                errors.append(
                    f"{loc}: unknown key(s) {sorted(unknown_keys)!r} -- bulk tasks "
                    f"(x-scheduled-tasks, top-level) take no `filter`; that concept "
                    f"belongs to entity-level x-scheduled-task's single-row-scan "
                    f"design. Bulk mode calls its handler directly, once, with no "
                    f"row selection -- put any filtering the handler needs inside "
                    f"the handler itself."
                )

            task_id = item.get('task_id')
            if not isinstance(task_id, str) or not task_id:
                errors.append(
                    f"{loc}.task_id is required and must be a non-empty string (it "
                    f"doubles as the registry key and the "
                    f"/api/scheduled-tasks/[task] URL segment -- shared namespace "
                    f"with entity-level x-scheduled-task)."
                )
            else:
                prior_owner = _scheduled_task_ids.get(task_id)
                if prior_owner:
                    errors.append(
                        f"{loc}.task_id {task_id!r} is also declared by "
                        f"{prior_owner!r} -- task_id must be unique across the "
                        f"schema (entity-level x-scheduled-task and top-level "
                        f"x-scheduled-tasks share one namespace)."
                    )
                else:
                    _scheduled_task_ids[task_id] = f'{loc} (bulk, no entity)'
                # Issue #789: the reserved `payment_reconciliation` task calls
                # lib/payment/reconcile.ts, which exists only when some entity
                # declares x-payment: true.
                if task_id == 'payment_reconciliation' and not any(
                    isinstance(_d, dict) and _d.get('x-payment') is True
                    for _d in (schema.get('definitions') or {}).values()
                ):
                    errors.append(
                        f"{loc}.task_id 'payment_reconciliation' is a reserved task id that "
                        f"settles x-payment records (lib/payment/reconcile.ts), but no entity "
                        f"declares x-payment: true. Remove the task, or declare x-payment on "
                        f"the entity that takes payments."
                    )

            handler = item.get('handler')
            if not isinstance(handler, str) or not re.match(r'^[A-Za-z_$][A-Za-z0-9_$]*$', handler):
                errors.append(
                    f"{loc}.handler is required and must be a valid TypeScript "
                    f"identifier (the exported function name in "
                    f"lib/scheduled-tasks/<task_id>/service_scheduled_handler.ts), "
                    f"got {handler!r}."
                )

            # `interval` is optional (cmd_1208) -- see the entity-level check above.
            interval = item.get('interval')
            if interval is not None and (not isinstance(interval, str) or not interval):
                errors.append(
                    f"{loc}.interval, when present, must be a non-empty cron "
                    f"expression string (5-field cron; generate.py writes it "
                    f"verbatim into vercel.json's `crons` array, and task:run-all "
                    f"reads it as 'when this task is due'). Omit the key to "
                    f"schedule the task through task:run-all only."
                )

            depends_on = item.get('depends_on')
            if depends_on is not None:
                if not isinstance(depends_on, list) or not all(
                    isinstance(d, str) and d for d in depends_on
                ):
                    errors.append(
                        f"{loc}.depends_on must be a list of non-empty task_id "
                        f"strings, got {depends_on!r}."
                    )
                elif isinstance(task_id, str) and task_id:
                    _scheduled_task_depends_on[task_id] = (depends_on, loc)

    # -----------------------------------------------------------------------
    # 15.6. depends_on: graph validation -- self-dependency, dangling
    #       reference, cycle detection (cmd_1148). Generation-time,
    #       fail-closed, same discipline this project already applies to
    #       x-state-machines diagrams (16, below) -- a schema-authoring
    #       error here must be rejected loudly at `generate-code` time, not
    #       discovered at runtime as a job that waits forever on a
    #       predecessor that can never complete (dangling) or on itself
    #       (cycle). Runs after both the entity-level (15) and bulk (15.5)
    #       loops so every task_id is known regardless of declaration
    #       order -- a `depends_on` may name a task declared later in the
    #       schema than the one declaring it.
    # -----------------------------------------------------------------------
    _depends_on_graph = {}
    for _dep_task_id, (_deps, _loc) in _scheduled_task_depends_on.items():
        for _dep in _deps:
            if _dep == _dep_task_id:
                errors.append(
                    f"{_loc}: depends_on names {_dep_task_id!r} itself -- a task "
                    f"cannot depend on its own completion."
                )
            elif _dep not in _scheduled_task_ids:
                errors.append(
                    f"{_loc}: depends_on names {_dep!r}, which is not declared "
                    f"anywhere in x-scheduled-tasks/x-scheduled-task -- a typo, "
                    f"or a task since renamed/removed with a stale dependency "
                    f"left behind."
                )
        # The cycle-detection graph below deliberately excludes self-edges
        # and dangling references -- both are already reported above with
        # their own clearer message, and letting them into the graph would
        # only produce a confusing second error naming the same edge.
        _depends_on_graph[_dep_task_id] = [
            _d for _d in _deps if _d != _dep_task_id and _d in _scheduled_task_ids
        ]

    _WHITE, _GRAY, _BLACK = 0, 1, 2
    _dfs_color = {tid: _WHITE for tid in _depends_on_graph}
    _reported_cycles = set()

    def _walk_depends_on_cycle(start):
        stack = [(start, iter(_depends_on_graph.get(start, [])))]
        path = [start]
        _dfs_color[start] = _GRAY
        while stack:
            node, edges_iter = stack[-1]
            advanced = False
            for dep in edges_iter:
                if _dfs_color.get(dep, _WHITE) == _GRAY:
                    cycle_start = path.index(dep)
                    cycle = path[cycle_start:] + [dep]
                    key = tuple(sorted(set(cycle)))
                    if key not in _reported_cycles:
                        _reported_cycles.add(key)
                        errors.append(
                            "depends_on cycle detected: "
                            + " -> ".join(cycle)
                            + " -- a task can never depend, even indirectly, on "
                              "its own future completion."
                        )
                elif _dfs_color.get(dep, _WHITE) == _WHITE:
                    _dfs_color[dep] = _GRAY
                    path.append(dep)
                    stack.append((dep, iter(_depends_on_graph.get(dep, []))))
                    advanced = True
                    break
            if not advanced:
                _dfs_color[node] = _BLACK
                stack.pop()
                path.pop()

    for _task_id in _depends_on_graph:
        if _dfs_color[_task_id] == _WHITE:
            _walk_depends_on_cycle(_task_id)

    # Vercel's per-project cron-job limit is 100, unchanged across Hobby/Pro/
    # Enterprise (last confirmed 2026-07-15 —
    # https://vercel.com/docs/cron-jobs/usage-and-pricing). generate.py writes
    # one `crons` entry per declared task_id (entity-level x-scheduled-task
    # AND top-level x-scheduled-tasks both count -- one shared TASK_REGISTRY,
    # one shared vercel.json `crons` array) into vercel.json, so a schema that
    # declares more than that must fail here — loudly, at generate time —
    # rather than silently emitting a vercel.json Vercel would reject at
    # deploy (cmd_781 AC5: no silent drop). GCP deployments
    # (x-cloud.provider: gcp) don't write vercel.json crons at all — see
    # generate.py's `_write_vercel_json_crons` — so the limit doesn't apply
    # there.
    _x_cloud = schema.get('x-cloud') or {}
    _cloud_provider = _x_cloud.get('provider', '') if _x_cloud.get('enabled') else ''
    if _cloud_provider != 'gcp' and len(_scheduled_task_ids) > 100:
        errors.append(
            f"{len(_scheduled_task_ids)} scheduled task_id(s) declared (entity-level "
            f"x-scheduled-task + top-level x-scheduled-tasks combined), exceeding "
            f"Vercel's 100-cron-jobs-per-project limit (all plans, "
            f"docs/knowledge/scheduled-task-operations.md). Reduce the number of "
            f"distinct task_ids, or dispatch multiple filters from within one handler."
        )

    # -----------------------------------------------------------------------
    # 15.7. x-payment (Issue #775): the record lifecycle needs a Stripe Price
    #       for the Checkout Session and a delete path to remove an unpaid
    #       (provisional) record. x-payment stays a bare boolean; the Price's
    #       source is a field-name convention (payment_config.py): the entity's
    #       own `stripe_price_id`, else exactly one foreign key to an entity
    #       that declares it.
    #       Checked on whichever definition carries the key (the raw '__x'
    #       half after build_user_schema.py, the bare entity otherwise).
    # -----------------------------------------------------------------------
    for def_key, defn in defs.items():
        if not isinstance(defn, dict) or 'x-payment' not in defn:
            continue
        xpay = defn['x-payment']
        entity = def_key[2:] if def_key.startswith('__') else def_key
        if xpay is not True and xpay is not False:
            errors.append(
                f"Definition '{entity}': x-payment must be the boolean true (or false), got "
                f"{xpay!r}. It takes no options: the Price comes from a "
                f"'{PAYMENT_PRICE_ID_FIELD}' field."
            )
            continue
        if xpay is False:
            continue
        pay_props = get_entity_properties(def_key, schema)
        pay_required = get_entity_required(def_key, schema)
        price_source = resolve_payment_price_source(pay_props, schema)
        if price_source['kind'] == 'none':
            errors.append(
                f"Definition '{entity}': x-payment: true requires a '{PAYMENT_PRICE_ID_FIELD}' "
                f"field (string, a Stripe Price id) on the entity itself or on exactly one entity "
                f"it has a foreign key to -- found neither."
            )
        elif price_source['kind'] == 'ambiguous':
            found = ', '.join(
                f"'{c['fk_field']}' -> '{c['target']}'" for c in price_source['candidates']
            )
            errors.append(
                f"Definition '{entity}': x-payment: true could not resolve "
                f"'{PAYMENT_PRICE_ID_FIELD}' -- found it on more than one related entity via "
                f"foreign keys {found}. The Price source must be unambiguous: remove one of the "
                f"relationships, or declare '{PAYMENT_PRICE_ID_FIELD}' on '{entity}' itself."
            )
        else:
            if price_source['kind'] == 'self':
                price_owner, price_owner_props = entity, pay_props
                price_owner_required = pay_required
            else:
                price_owner = price_source['target']
                price_owner_props = get_entity_properties(price_owner, schema)
                price_owner_required = get_entity_required(price_owner, schema)
            price_def = price_owner_props[PAYMENT_PRICE_ID_FIELD] or {}
            got_type = price_def.get('type')
            if got_type != 'string':
                errors.append(
                    f"Definition '{price_owner}': x-payment field '{PAYMENT_PRICE_ID_FIELD}' must "
                    f"be of type 'string', got {got_type!r}."
                )
            if not field_always_has_value(PAYMENT_PRICE_ID_FIELD, price_owner_props, price_owner_required):
                errors.append(
                    f"Definition '{price_owner}': x-payment field '{PAYMENT_PRICE_ID_FIELD}' must "
                    f"be required (a non-nullable column) -- a record without it has nothing to charge."
                )
            if price_source['kind'] == 'self' and 'default' not in price_def:
                errors.append(
                    f"Definition '{entity}': x-payment field '{PAYMENT_PRICE_ID_FIELD}' must declare "
                    f"a `default:` (with a matching Prisma @default). It is excluded from client "
                    f"input so a buyer cannot choose the Price, and the default is what every "
                    f"record is charged; to price per related record, declare the field on that "
                    f"related entity instead."
                )
        # x-generate lives on the bare entity after build_user_schema.py.
        pay_gen = (defs.get(entity, {}).get('x-generate') or defn.get('x-generate') or {})
        if pay_gen.get('delete') is False:
            errors.append(
                f"Definition '{entity}': x-payment: true requires x-generate.delete to stay "
                f"enabled -- an unpaid (expired or failed) record is removed through the "
                f"entity's generated delete function."
            )

    # -----------------------------------------------------------------------
    # 16. x-state-machines precondition guard (Issue #696, state-transition
    #     Stage 1 PR1; see state-transition-generator-design.md's input-
    #     placement and diagram-validation sections). No-op when the
    #     top-level pointer map is absent (the design's opt-in guarantee).
    #     Checks field existence/type and pointer-entry ambiguity, neither
    #     of which requires reading a pointed-to .mmd file's own contents
    #     (states/edges) — the Mermaid parser and the remaining diagram-
    #     content validation cases are PR2's scope. A third, entity-level
    #     check ("Case E") used to live here too, rejecting a pointer entry
    #     outright whenever the entity's import route could not converge
    #     through service.ts; it has been removed in favor of a field-level
    #     fix in build_context.py (see the comment further below).
    # -----------------------------------------------------------------------
    _state_machine_pointers = schema.get('x-state-machines')
    if _state_machine_pointers:
        if not isinstance(_state_machine_pointers, dict):
            errors.append(
                f"x-state-machines must be a mapping of '{{model}}.{{field}}: "
                f"path/to.mmd' entries, got "
                f"{type(_state_machine_pointers).__name__}."
            )
            _state_machine_pointers = {}

        # (ii) ambiguity — two entries naming the same (model, field) pair.
        # A literal duplicate YAML key can't survive yaml.safe_load (the
        # later occurrence silently wins, so by the time this dict exists
        # there is only one) — the real way two distinct keys collide is the
        # raw/view '__' split alias (e.g. 'goods_receipt.status' and
        # '__goods_receipt.status' naming the identical underlying model +
        # field). Strip a leading '__' from the model segment before
        # comparing.
        _sm_resolved_pairs: dict[tuple[str, str], list[str]] = {}
        for _sm_key in _state_machine_pointers:
            if not isinstance(_sm_key, str) or '.' not in _sm_key:
                errors.append(
                    f"x-state-machines key {_sm_key!r} must be of the form "
                    f"'{{model}}.{{field}}' (state-transition-generator-"
                    f"design.md's input-placement section)."
                )
                continue
            _sm_model, _sm_field = _sm_key.rsplit('.', 1)
            _sm_model_resolved = _sm_model[2:] if _sm_model.startswith('__') else _sm_model
            _sm_resolved_pairs.setdefault((_sm_model_resolved, _sm_field), []).append(_sm_key)

        for (_pair_model, _pair_field), _owning_keys in _sm_resolved_pairs.items():
            if len(_owning_keys) > 1:
                errors.append(
                    f"x-state-machines: {sorted(_owning_keys)!r} all name the "
                    f"same (model, field) pair ({_pair_model!r}, "
                    f"{_pair_field!r}) — ambiguous, which diagram governs? "
                    f"Each governed (model, field) pair must have exactly "
                    f"one pointer entry."
                )

        # (i) field existence/type, per declared pointer entry.
        for _sm_key, _sm_path in _state_machine_pointers.items():
            if not isinstance(_sm_key, str) or '.' not in _sm_key:
                continue  # already reported above
            _sm_model, _sm_field = _sm_key.rsplit('.', 1)
            _sm_model_def = _raw_def(_sm_model, schema)
            _sm_model_props = _sm_model_def.get('properties') or {}

            if 'id' not in _sm_model_props:
                errors.append(
                    f"x-state-machines['{_sm_key}']: model '{_sm_model}' "
                    f"does not exist in this schema."
                )
                continue

            _sm_field_def = _sm_model_props.get(_sm_field)
            if _sm_field_def is None:
                errors.append(
                    f"x-state-machines['{_sm_key}']: model '{_sm_model}' has "
                    f"no field '{_sm_field}'."
                )
            else:
                _sm_is_enum_like = (
                    bool(_sm_field_def.get('_prisma_native_enum_type'))
                    or (
                        isinstance(_sm_field_def.get('enum'), list)
                        and bool(_sm_field_def.get('enum'))
                    )
                )
                if not _sm_is_enum_like:
                    errors.append(
                        f"x-state-machines['{_sm_key}']: field '{_sm_field}' "
                        f"on model '{_sm_model}' is type "
                        f"{_get_actual_type(_sm_field_def)!r} with no "
                        f"declared enum values — a state-transition-"
                        f"governed field must be an enum (nativeEnum or a "
                        f"plain 'enum:' list); a diagram's state names have "
                        f"nowhere to map onto otherwise."
                    )

            # -------------------------------------------------------------
            # Diagram-content checks (Issue #696 state-transition Stage 1
            # PR2a-2; state-transition-generator-design.md's Fail-Closed
            # Diagram Validation table rows that DO require reading the
            # pointed-to .mmd file's own contents — unreachable/dead-end/
            # duplicate/stale-ref, plus Case D). PR2a-1
            # (state_machine_parser.py) supplies the parser; this is its
            # first real consumer.
            #
            # Path resolution: there is no pre-existing "resolve a schema-
            # embedded relative file path" convention elsewhere in this file
            # to reuse (validate_schema() itself takes no schema_path/
            # base_dir argument, and the other Path-based checks here all
            # resolve prisma_schema_path, a caller-supplied absolute path,
            # never a path read out of the schema content itself). Resolved
            # here relative to the current working directory instead,
            # matching how the real npm scripts (package.json's
            # generate-code/validate:schema) already invoke
            # build_user_schema.py/generate.py/validate_schema_cli.py with
            # cwd-relative arguments (`code_generator/json_schema.yaml`,
            # `./`) from the project root — not a new convention invented
            # from a blank slate, but also not a literal reuse of an
            # existing resolver, since none existed. Flagged for review as
            # a judgment call, not a verified pre-existing pattern.
            # -------------------------------------------------------------
            try:
                _sm_mmd_text = Path(_sm_path).read_text()
            except OSError:
                errors.append(
                    f"x-state-machines['{_sm_key}']: pointed-to file "
                    f"'{_sm_path}' does not exist."
                )
                continue

            _sm_diagram = parse_state_machine_diagram(_sm_mmd_text)
            if isinstance(_sm_diagram, ParseError):
                _sm_loc = (
                    f" (line {_sm_diagram.line_number}: {_sm_diagram.line_text!r})"
                    if _sm_diagram.line_number else ""
                )
                errors.append(
                    f"x-state-machines['{_sm_key}']: '{_sm_path}': "
                    f"{_sm_diagram.message}{_sm_loc}"
                )
                continue

            _sm_reachable = _state_machine_reachable_states(
                _sm_diagram.initial_states, _sm_diagram.edges,
            )
            _sm_unreachable = sorted(_sm_diagram.states - _sm_reachable)
            if _sm_unreachable:
                errors.append(
                    f"x-state-machines['{_sm_key}']: '{_sm_path}': "
                    f"unreachable state(s) {_sm_unreachable!r} — no path "
                    f"from a declared initial state ('[*] --> state') "
                    f"reaches them."
                )

            # cmd_1145: a self-edge ("X --> X") is never counted as a real
            # way out here. assertTransitionAllowed()'s own fromState ===
            # toState rule (state_transitions.ts.jinja2) already permits a
            # same-state transition unconditionally, with or without a
            # matching diagram edge -- so a state whose ONLY declared
            # outgoing edge targets itself has no real exit at runtime any
            # more than a state with zero declared edges does. Excluding
            # self-edges from this "has an outgoing edge" test is what
            # surfaces that case as the dead end it actually is.
            _sm_dead_ends = sorted(
                s for s in _sm_diagram.states
                if not any(frm == s and to != s for frm, to in _sm_diagram.edges)
                and s not in _sm_diagram.terminal_states
            )
            if _sm_dead_ends:
                errors.append(
                    f"x-state-machines['{_sm_key}']: '{_sm_path}': "
                    f"dead-end state(s) {_sm_dead_ends!r} have no outgoing "
                    f"edge and are not declared terminal "
                    f"('state --> [*]')."
                )

            _sm_dupe_edges = sorted(
                {edge for edge, n in Counter(_sm_diagram.edges).items() if n > 1}
            )
            if _sm_dupe_edges:
                errors.append(
                    f"x-state-machines['{_sm_key}']: '{_sm_path}': "
                    f"duplicate edge(s) {_sm_dupe_edges!r} — two edges "
                    f"declared between the same (fromState, toState) pair; "
                    f"nothing can disambiguate which edge's condition/"
                    f"effect should apply."
                )

            # Stale-ref (an edge referencing a state name never declared as
            # a node): unreachable via THIS parser's own grammar as things
            # stand — state_machine_parser.py adds both endpoints of every
            # bare "state --> state" edge to StateMachineDiagram.states as a
            # side effect of parsing it, so _sm_diagram.edges' endpoints are
            # always a subset of _sm_diagram.states by construction; no real
            # .mmd text can produce a StateMachineDiagram that fails this
            # check. Kept anyway as a defensive/forward-compatible check
            # (harmless today, would start mattering if a future parser
            # revision ever adds a bare state-declaration construct
            # decoupled from edges) — see
            # test_stale_ref_state_via_monkeypatched_parser for how this is
            # exercised without a real reachable .mmd input, and this PR's
            # own report for this being flagged as a design note rather
            # than swept under.
            _sm_stale_refs = sorted(
                {s for edge in _sm_diagram.edges for s in edge} - _sm_diagram.states
            )
            if _sm_stale_refs:
                errors.append(
                    f"x-state-machines['{_sm_key}']: '{_sm_path}': edge(s) "
                    f"reference undeclared state(s) {_sm_stale_refs!r}."
                )

            # Issue #715: every value in the governed field's own enum must
            # be a state the diagram declares. Without this, adding an enum
            # value and forgetting the diagram generates cleanly, the value
            # still shows up as a selectable UI option (i18n scaffolding
            # follows the enum), and every write path then rejects it with
            # a generic "not a valid initial state"/"no such transition"
            # error that looks like any other invalid value.
            if _sm_field_def is not None:
                _sm_enum_values = _sm_field_def.get('enum')
                if isinstance(_sm_enum_values, list):
                    _sm_enum_missing = [
                        str(v) for v in _sm_enum_values
                        if v is not None and str(v) not in _sm_diagram.states
                    ]
                    if _sm_enum_missing:
                        errors.append(
                            f"x-state-machines['{_sm_key}']: model "
                            f"'{_sm_model}' field '{_sm_field}' declares "
                            f"enum value(s) {_sm_enum_missing!r} that "
                            f"diagram '{_sm_path}' never mentions — add "
                            f"them to the diagram (every write of a value "
                            f"the diagram lacks is rejected at runtime), "
                            f"or remove them from the enum."
                        )

            # Default-value fail-closed check (Issue #710 corollary): a
            # governed field's own JSON Schema `default`, when declared,
            # must itself be one of this diagram's declared initial
            # state(s) ('[*] --> state'). This is the counterpart that
            # makes service_validation.ts.jinja2's create/update guards
            # (Issue #710's own fix) safe to let a client-omitted field
            # fall through unchecked: that write path relies on the
            # column's DB/Prisma default landing the row in a legal
            # diagram state without ever calling assertInitialStateAllowed
            # at all. Without this generation-time guarantee, a future
            # schema edit could point a governed field's default somewhere
            # the diagram never declares as an initial state, and an
            # omitted-field write would then silently create a row in a
            # state the diagram doesn't consider reachable from creation —
            # exactly the gap Issue #710 was filed over, reopened from the
            # schema-authoring side instead of the write-path side. See
            # service_validation.ts.jinja2's own comment at the matching
            # guards for the other half of this same causal link.
            if _sm_field_def is not None:
                _sm_default = _sm_field_def.get('default')
                if _sm_default is not None and str(_sm_default) not in _sm_diagram.initial_states:
                    errors.append(
                        f"x-state-machines['{_sm_key}']: model '{_sm_model}' "
                        f"field '{_sm_field}' declares default {_sm_default!r}, "
                        f"which is not one of the initial state(s) "
                        f"{sorted(_sm_diagram.initial_states)!r} declared by "
                        f"diagram '{_sm_path}' ('[*] --> state') — a write "
                        f"that omits this field "
                        f"would land in a state the diagram does not treat as "
                        f"a legal starting point."
                    )

            # Case D (x-approval structural conflict, narrowed): the
            # original difference-set check (every edge state must be in
            # x-approval's legal value set) was far broader than intended
            # and rejected real diagrams like goods_receipt_line's (an
            # on_approved with no set_fields at all, plus a 'split' state
            # an unrelated x-* mechanism writes that x-approval never
            # touches). The only structurally impossible shape is a single
            # edge direction: a rejected/withdrawn state transitioning
            # straight to the approved state — that skips the approval
            # decision itself. The reverse (approved -> rejected/withdrawn)
            # is a legitimate revocation path and must never be flagged;
            # reuses resolve_set_fields() rather than re-deriving
            # set_fields resolution independently.
            _sm_approval = approval_key.get(_sm_model_def)
            if _sm_field_def is not None and _sm_approval:
                _sm_entity_props = _sm_model_def.get('properties', {})

                _sm_on_approved_raw = (_sm_approval.get('on_approved') or {}).get('set_fields') or {}
                _sm_on_approved_resolved = resolve_set_fields(_sm_entity_props, _sm_on_approved_raw)
                _sm_on_approved_value = (
                    str(_sm_on_approved_resolved[_sm_field])
                    if _sm_field in _sm_on_approved_resolved else None
                )

                # No on_approved.set_fields for this field (e.g.
                # goods_receipt_line, whose on_approved only sets
                # emit_hook) — the forbidden edge shape can't even be
                # expressed, so no diagram content can trip this check.
                if _sm_on_approved_value is not None:
                    _sm_reject_withdraw_values = set()
                    for _sm_stage in ('on_rejected', 'on_withdrawn'):
                        _sm_stage_raw = (_sm_approval.get(_sm_stage) or {}).get('set_fields') or {}
                        _sm_stage_resolved = resolve_set_fields(_sm_entity_props, _sm_stage_raw)
                        if _sm_field in _sm_stage_resolved:
                            _sm_reject_withdraw_values.add(str(_sm_stage_resolved[_sm_field]))

                    _sm_case_d_edges = sorted(
                        edge for edge in _sm_diagram.edges
                        if edge[0] in _sm_reject_withdraw_values
                        and edge[1] == _sm_on_approved_value
                    )
                    if _sm_case_d_edges:
                        errors.append(
                            f"x-state-machines['{_sm_key}']: model '{_sm_model}' "
                            f"also declares x-approval for field '{_sm_field}'; "
                            f"diagram '{_sm_path}' edge(s) {_sm_case_d_edges!r} "
                            f"transition directly from a rejected/withdrawn "
                            f"state to the approved state "
                            f"({_sm_on_approved_value!r}) — structurally "
                            f"impossible, since only the approval decision "
                            f"itself may set that value (Case D)."
                        )

            # An entity-level "Case E" ban, and later a field-level CSV
            # import lockout that replaced it, both used to live here / in
            # build_context.py. Both removed: whether an entity's import
            # route converges through service.ts and whether one of its
            # fields is governed by a state-transition diagram are
            # independent questions, and transition legality is an
            # ordinary write-path check like any other constraint — not
            # something an entry point special-cases. A governed field's
            # CSV column is imported like any other column; the write path
            # (validateOnAdd/Update) is responsible for rejecting a value
            # that isn't a legal transition target, exactly as it would
            # reject any other invalid value.

    # -----------------------------------------------------------------------
    # x-exclusive-parents
    # -----------------------------------------------------------------------
    errors.extend(_exclusive_parents_errors(schema))

    # -----------------------------------------------------------------------
    # x-create-inline
    # -----------------------------------------------------------------------
    errors.extend(_create_inline_errors(schema))
    errors.extend(_child_custom_component_errors(schema))

    # -----------------------------------------------------------------------
    # x-version-of
    # -----------------------------------------------------------------------
    errors.extend(version_of_errors(schema))

    # -----------------------------------------------------------------------
    # Report
    # -----------------------------------------------------------------------
    if errors:
        bullet_list = '\n'.join(f"  • {e}" for e in errors)
        raise SchemaValidationError(
            f"Schema validation failed — {len(errors)} error(s) must be fixed "
            f"before generation can proceed:\n\n{bullet_list}\n"
        )
