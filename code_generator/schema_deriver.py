"""Prisma-driven raw-entity derivation for the cmd_395 Stage 3 schema builder.

Design doc: planning/cmd395-schema-restructuring-design.md Sec.3 (Category
A/B/C/D derivability analysis), Sec.5 (R2 intermediate schema), Sec.7 (R4
annotation classification table).

This module has two responsibilities:

1. `parse_prisma_schema()` -- a small, purpose-built (not general-purpose)
   Prisma DSL reader. It only extracts what Sec.3 Category A/B need: scalar
   field type/nullable/default, the `@id` marker, `@updatedAt`, and which
   scalar FK column feeds which `@relation(...)` object field (so a column
   like `role_id` can be resolved to its target model `role`).

2. `derive_raw_entity()` -- given a Prisma model and the *exposed field
   name set* the user schema declares (via `fields:`), reconstructs the
   legacy-shape raw entity dict (`type`, `required`, `properties`) that
   `generate.py` expects, byte/structure-compatible with the pre-Stage-3
   `code_generator/json_schema.yaml`.

Field *exposure* itself is NOT derived from Prisma -- Sec.3's Category A
table describes what's derivable once a field is already chosen for
exposure, not which Prisma columns become JSON schema properties. (Proof:
`user`'s Prisma model has `tenant_id`, `emailVerified`, `mfa_secret`,
`created_at`, etc., none of which ever appeared as `user` JSON schema
properties even pre-Stage-3.) So the user schema's `fields:` map is the
source of truth for the exposed set; this module only fills in what's
mechanically derivable for each already-chosen field.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as _dc_field
from pathlib import Path

# Category A scalar type mapping (design doc Sec.3 Category A table).
# `Decimal`: mapped to "string", not "number" -- per ruling (cmd_705, 2026-08-15).
# Prisma's Decimal (decimal.js) round-trips through a JS `number` with float
# rounding error (e.g. 0.1 + 0.2); a string preserves exact precision through
# JSON response / form value / CSV round-trip. See
# `_prisma_decimal_type` below for how downstream codegen distinguishes a
# Decimal-backed string field from an ordinary string field.
_SCALAR_JSON_TYPE = {
    "String": "string",
    "Boolean": "boolean",
    "Int": "integer",
    "DateTime": "string",
    "Decimal": "string",
    # `Json`: any JSON value. Mapped to "object" with the `_prisma_json_type`
    # marker (below); the generator passes the value through untouched and
    # renders no input for it (an editable Json field needs an
    # x-custom-component, e.g. dashboard_widget.filter_conditions, Issue #907).
    "Json": "object",
}

_CUID_PATTERN = "^c[a-z0-9]{24,}$"

_ATTR_RE = re.compile(r'@(\w+)(?:\(((?:[^()]|\([^()]*\))*)\))?')
_FIELD_HEAD_RE = re.compile(
    r'^(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s+(?P<type>[A-Za-z_][A-Za-z0-9_]*)(?P<list>\[\])?(?P<opt>\?)?'
)
_RELATION_FIELDS_RE = re.compile(r'fields\s*:\s*\[([^\]]*)\]')
# `@relation("name", ...)` or `@relation(name: "name", ...)`
_RELATION_NAME_RE = re.compile(r'^\s*(?:name\s*:\s*)?"([^"]*)"')
_BLOCK_UNIQUE_RE = re.compile(r'@@unique\(\s*\[([^\]]*)\]')
_BLOCK_INDEX_RE = re.compile(r'@@index\(\s*\[([^\]]*)\]')
# `@db.Decimal(precision, scale)` -- not matched by _ATTR_RE (its `@(\w+)`
# group can't cross the `.`). Only `scale` is consumed downstream (max
# decimal places for input format validation); precision is parsed too for
# completeness but not currently used.
_DB_DECIMAL_RE = re.compile(r'@db\.Decimal\(\s*(\d+)\s*,\s*(\d+)\s*\)')


class SchemaDivergenceError(Exception):
    """Raised when a user-schema annotation contradicts derivable Prisma fact (R5)."""


@dataclass
class PrismaField:
    name: str
    prisma_type: str
    nullable: bool
    is_list: bool
    is_id: bool = False
    is_unique: bool = False
    is_updated_at: bool = False
    has_default: bool = False
    default_value: object = None
    default_is_dynamic: bool = False  # now(), cuid(), uuid() -- not a literal
    is_relation_object: bool = False
    relation_fk_fields: tuple = ()  # local scalar FK column names, for relation-object fields
    relation_name: str | None = None  # @relation("name", ...) -- pairs the two sides of a relation
    decimal_precision: int | None = None  # @db.Decimal(p, s) -- p
    decimal_scale: int | None = None  # @db.Decimal(p, s) -- s


@dataclass
class PrismaModel:
    name: str
    fields: dict = _dc_field(default_factory=dict)
    unique_constraints: list = _dc_field(default_factory=list)
    # The leftmost column of every `@@index([...])` (Issue #901): what the
    # list query may filter and sort by. See indexed_columns().
    index_leading_columns: list = _dc_field(default_factory=list)

    def indexed_columns(self) -> set:
        """Columns Postgres can search through an index on their own: the
        `@id` column, every field-level `@unique`, and the leftmost column of
        every `@@unique([...])` and `@@index([...])`. A column that is only a
        trailing entry of a composite index does not count (the same rule
        validate.py's _leftmost_indexed_columns() applies)."""
        cols = {f.name for f in self.fields.values() if (f.is_id or f.is_unique) and not f.is_relation_object}
        cols.update(group[0] for group in self.unique_constraints if group)
        cols.update(self.index_leading_columns)
        return cols

    def fk_target(self, fk_field_name: str):
        """Return the target model name for scalar FK column `fk_field_name`, or None."""
        for f in self.fields.values():
            if f.is_relation_object and fk_field_name in f.relation_fk_fields:
                return f.prisma_type
        return None


def _parse_default(raw: str):
    raw = raw.strip()
    if raw in ("now()",):
        return None, True
    if raw.endswith("()"):
        # cuid(), uuid(), autoincrement(), etc. -- dynamic, not a literal value
        return None, True
    if raw == "true":
        return True, False
    if raw == "false":
        return False, False
    if raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1], False
    try:
        if "." in raw:
            return float(raw), False
        return int(raw), False
    except ValueError:
        return raw, False


def _parse_field_line(line: str) -> PrismaField | None:
    line = line.split("//", 1)[0].strip()
    if not line:
        return None
    head = _FIELD_HEAD_RE.match(line)
    if not head:
        return None
    name = head.group("name")
    prisma_type = head.group("type")
    is_list = bool(head.group("list"))
    nullable = bool(head.group("opt"))
    rest = line[head.end():]

    is_id = False
    is_unique = False
    is_updated_at = False
    has_default = False
    default_value = None
    default_is_dynamic = False
    is_relation_object = False
    relation_fk_fields: tuple = ()
    relation_name = None
    decimal_precision = None
    decimal_scale = None

    m_decimal = _DB_DECIMAL_RE.search(rest)
    if m_decimal:
        decimal_precision = int(m_decimal.group(1))
        decimal_scale = int(m_decimal.group(2))

    for attr_name, attr_args in _ATTR_RE.findall(rest):
        if attr_name == "id":
            is_id = True
        elif attr_name == "unique":
            is_unique = True
        elif attr_name == "updatedAt":
            is_updated_at = True
        elif attr_name == "default":
            has_default = True
            default_value, default_is_dynamic = _parse_default(attr_args)
        elif attr_name == "relation":
            is_relation_object = True
            m_name = _RELATION_NAME_RE.match(attr_args or "")
            if m_name:
                relation_name = m_name.group(1)
            m = _RELATION_FIELDS_RE.search(attr_args or "")
            if m:
                relation_fk_fields = tuple(
                    part.strip() for part in m.group(1).split(",") if part.strip()
                )
        # @db.* -- not needed for json-schema derivation, ignored

    return PrismaField(
        name=name,
        prisma_type=prisma_type,
        nullable=nullable,
        is_list=is_list,
        is_id=is_id,
        is_unique=is_unique,
        is_updated_at=is_updated_at,
        has_default=has_default,
        default_value=default_value,
        default_is_dynamic=default_is_dynamic,
        is_relation_object=is_relation_object,
        relation_fk_fields=relation_fk_fields,
        relation_name=relation_name,
        decimal_precision=decimal_precision,
        decimal_scale=decimal_scale,
    )


def parse_prisma_schema(path: Path) -> dict:
    """Parse `schema.prisma`, returning {model_name: PrismaModel}.

    Only `model` blocks are read (datasource/generator blocks are skipped).
    Brace-depth tracked per line so a model body can't be mis-terminated by
    a stray `}` inside an attribute (none occur in practice here, but this
    is cheap insurance).
    """
    text = path.read_text(encoding="utf-8")
    models: dict = {}

    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r'^\s*model\s+(\w+)\s*\{\s*$', lines[i])
        if not m:
            i += 1
            continue
        model_name = m.group(1)
        depth = 1
        i += 1
        body_lines = []
        while i < len(lines) and depth > 0:
            depth += lines[i].count("{") - lines[i].count("}")
            if depth > 0:
                body_lines.append(lines[i])
            i += 1

        model = PrismaModel(name=model_name)
        for raw_line in body_lines:
            stripped = raw_line.strip()
            if stripped.startswith("@@unique"):
                mu = _BLOCK_UNIQUE_RE.search(stripped)
                if mu:
                    model.unique_constraints.append(
                        [p.strip() for p in mu.group(1).split(",") if p.strip()]
                    )
                continue
            if stripped.startswith("@@index"):
                mi = _BLOCK_INDEX_RE.search(stripped)
                # Only a B-tree index (Prisma's default) serves equality,
                # range and ORDER BY; a Gin / Gist / Hash / Brin index does not.
                mt = re.search(r'\btype:\s*(\w+)', stripped[mi.end():] if mi else '')
                if mi and (mt is None or mt.group(1) == "BTree"):
                    first = mi.group(1).split(",", 1)[0].strip()
                    # `@@index([title(ops: raw("gin_trgm_ops"))], type: Gin)` -- the
                    # column name before any argument list.
                    first = first.split("(", 1)[0].strip()
                    if first:
                        model.index_leading_columns.append(first)
                continue
            if stripped.startswith("@@") or not stripped:
                continue
            pf = _parse_field_line(stripped)
            if pf is not None:
                model.fields[pf.name] = pf
        models[model_name] = model
    return models


def collect_unique_columns(models: dict) -> dict:
    """Return ``{model_name: {'single': [col, ...], 'composite': [[col, ...], ...]}}``.

    `single` lists columns carrying a field-level `@unique`; `composite` lists
    every `@@unique([...])` column group. The `@id` column is deliberately
    excluded -- it is always a generated cuid, so it can never be the key a
    deterministic test fixture is looked up by.

    This is a Prisma-only fact that intentionally does NOT flow into the
    derived JSON schema (`derive_property`): uniqueness constrains *writes*,
    not the JSON shape, and the Stage 2/4 golden references assert the derived
    shape byte-for-byte. Consumers (currently `generators_test.py`, for
    find-or-create idempotency in the Cypress populate helpers) read it
    straight off the parsed Prisma models instead.
    """
    out: dict = {}
    for model_name, model in models.items():
        out[model_name] = {
            "single": [f.name for f in model.fields.values() if f.is_unique and not f.is_id],
            "composite": [list(cols) for cols in model.unique_constraints],
        }
    return out


def parse_prisma_enums(path: Path) -> dict:
    """Parse Prisma ``enum`` blocks from schema.prisma.
    Returns {EnumName: ['member1', 'member2', ...]}."""
    text = path.read_text(encoding="utf-8")
    enums: dict = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r'^\s*enum\s+(\w+)\s*\{\s*$', lines[i])
        if not m:
            i += 1
            continue
        enum_name = m.group(1)
        depth = 1
        i += 1
        members: list = []
        while i < len(lines) and depth > 0:
            depth += lines[i].count("{") - lines[i].count("}")
            if depth > 0:
                stripped = lines[i].strip().split("//", 1)[0].strip()
                if stripped and not stripped.startswith("@@"):
                    token = stripped.split()[0]
                    if token:
                        members.append(token)
            i += 1
        enums[enum_name] = members
    return enums


def _json_type_for(
    prisma_field: PrismaField,
    prisma_enums: dict | None = None,
) -> str:
    if prisma_enums and prisma_field.prisma_type in prisma_enums:
        return "string"  # Prisma nativeEnum maps to JSON string type
    if prisma_field.prisma_type not in _SCALAR_JSON_TYPE:
        raise SchemaDivergenceError(
            f"field '{prisma_field.name}': unsupported Prisma scalar type "
            f"'{prisma_field.prisma_type}' for JSON schema derivation"
        )
    return _SCALAR_JSON_TYPE[prisma_field.prisma_type]


def derive_property(
    model: PrismaModel,
    field_name: str,
    user_field_overrides: dict,
    prisma_enums: dict | None = None,
) -> dict:
    """Derive one property dict for `field_name` on `model` (Category A/B),
    then layer the user schema's Category C overrides (`user_field_overrides`)
    on top, verbatim, per fields: {...} in the new user_schema.yaml.
    """
    if field_name not in model.fields:
        raise SchemaDivergenceError(
            f"user schema declares field '{field_name}' on entity '{model.name}' "
            f"but no such column exists in the Prisma model"
        )
    pf = model.fields[field_name]
    base_type = _json_type_for(pf, prisma_enums)

    prop: dict = {}
    legacy_nullable_style = bool(user_field_overrides.get("_legacy_nullable_style"))
    # `_non_nullable_override`: a rare pre-existing exception (e.g.
    # room_type.capacity is `Int?` in Prisma but the legacy JSON schema
    # never allowed a null value for it) -- kept verbatim rather than
    # silently "fixed" by the derivation.
    treat_as_nullable = pf.nullable and not user_field_overrides.get("_non_nullable_override")
    if treat_as_nullable and legacy_nullable_style:
        prop["type"] = base_type
        prop["nullable"] = True
    elif treat_as_nullable:
        prop["type"] = [base_type, "null"]
    else:
        prop["type"] = base_type

    if pf.prisma_type == "DateTime":
        prop["format"] = "date-time"

    if prisma_enums and pf.prisma_type in prisma_enums:
        # Internal marker (not a real JSON schema keyword, stripped before
        # any client-facing output): lets downstream TS codegen (get_ts_type)
        # emit the exact string-literal union Prisma generates for this
        # nativeEnum, instead of a generic `string`, so values assigned into
        # a Prisma `data: {...}` write are structurally typed. The exposed
        # `type` stays "string" above (Class B: API/JSON shape unchanged).
        prop["_prisma_native_enum_type"] = pf.prisma_type

    if pf.prisma_type == "Json":
        # Internal marker (not a real JSON schema keyword, stripped before any
        # client-facing output): a Prisma `Json` column. The value may be any
        # JSON (an array, for dashboard_widget.filter_conditions), so the
        # exposed `type: object` is only nominal; downstream codegen reads this
        # marker instead (TS type `any`, child-row default literal, read-only
        # grid column, OpenAPI schema without `type`).
        prop["_prisma_json_type"] = True

    if pf.prisma_type == "Decimal":
        # Internal marker (not a real JSON schema keyword, stripped before any
        # client-facing output): the exposed `type` is "string" above (a
        # deliberate product decision -- precision-preserving, avoids JS
        # float rounding error), but downstream codegen (form input
        # rendering, CSV coercion, display formatting, DataGrid-child
        # test-value seeding) needs to distinguish this from an ordinary
        # string field. Mirrors `_prisma_native_enum_type`.
        prop["_prisma_decimal_type"] = True
        if pf.decimal_scale is not None:
            # Auto-reflected from `@db.Decimal(p, s)` (Category A, like the
            # `default:` auto-reflection at cmd_574) -- not a user-schema
            # override. Used to bound the input format check's max decimal
            # places so a value the DB would reject on the scale (not the
            # rounding-error) axis gets a UI-level error instead of an opaque
            # Prisma write failure.
            prop["x-decimal-scale"] = pf.decimal_scale
        if pf.decimal_precision is not None:
            # Auto-reflected alongside x-decimal-scale (cmd_754): lets
            # generated-test value builders (generators_test.py) derive a
            # value that actually fits `@db.Decimal(p, s)` instead of a fixed
            # literal like '10.00', which overflows a narrow column such as
            # Decimal(5, 4).
            prop["x-decimal-precision"] = pf.decimal_precision

    fk_target = model.fk_target(field_name)
    if fk_target is not None and not user_field_overrides.get("_no_fk_pattern"):
        prop["pattern"] = _CUID_PATTERN

    # `default:` (cmd_574): a static Prisma `@default(...)` is now auto-
    # reflected into the derived json schema property (Category A) unless
    # the user schema already declares its own `default:` (Category C,
    # which always wins -- e.g. attachment.type intentionally omits
    # `default:` even though Prisma has `@default(0)`, to keep the UI from
    # auto-filling it). Dynamic Prisma defaults (now(), cuid(), uuid(),
    # autoincrement()) are excluded -- they're server-generated and have no
    # meaning as a UI default.
    if pf.has_default and pf.default_is_dynamic and not pf.nullable:
        # Internal marker (Issue #1463, not a real JSON schema keyword and
        # never part of client-facing output): a NOT NULL column whose value
        # the database supplies (`@default(now())`, `cuid()`, `uuid()`,
        # `autoincrement()`). It carries no `default:` (see below) and is not
        # in `required` (input may omit it), so without this marker the
        # validator could not tell it from a column that may hold null.
        # Read by validate.py's field_always_has_value().
        prop["_prisma_dynamic_default"] = True

    if "default" in user_field_overrides:
        prop["default"] = user_field_overrides["default"]
    elif pf.has_default and not pf.default_is_dynamic:
        prop["default"] = pf.default_value
        if pf.prisma_type == "Json" and isinstance(pf.default_value, str):
            # `@default("[]")`: Prisma writes a Json default as a string literal
            # holding JSON text (quotes inside escaped: `"{\"a\": 1}"`); the
            # property's default is the parsed value.
            try:
                prop["default"] = json.loads(json.loads(f'"{pf.default_value}"'))
            except ValueError as exc:
                raise SchemaDivergenceError(
                    f"field '{field_name}': Json @default is not valid JSON: {pf.default_value!r}"
                ) from exc

    # Layer Category C overrides (everything the user schema specified for
    # this field) on top -- these are never derivable from Prisma, so a
    # plain dict.update is correct: nothing above should collide except
    # `default`/`_legacy_nullable_style`, already resolved, and
    # `x-relationship`, resolved next.
    _PRIVATE_KEYS = ("default", "_legacy_nullable_style", "_required", "_non_nullable_override", "_no_fk_pattern")
    for key, value in user_field_overrides.items():
        if key in _PRIVATE_KEYS:
            continue
        if key == "x-relationship":
            prop["x-relationship"] = _derive_relationship(
                model, field_name, fk_target, value
            )
            continue
        prop[key] = value

    return prop


_NOT_SET = object()


def _derive_relationship(model: PrismaModel, field_name: str, fk_target, user_rel: dict) -> dict:
    if fk_target is None:
        raise SchemaDivergenceError(
            f"entity '{model.name}' field '{field_name}': user schema declares "
            f"x-relationship but Prisma has no @relation for this column"
        )
    explicit_target = user_rel.get("target")
    if explicit_target is not None and explicit_target != fk_target:
        raise SchemaDivergenceError(
            f"entity '{model.name}' field '{field_name}': x-relationship.target "
            f"'{explicit_target}' does not match Prisma-derived target '{fk_target}' (R5)"
        )
    # `type` defaults to the Prisma-derivable "many-to-one", but a handful
    # of FK columns carry a semantic variant Prisma has no concept of at
    # all (e.g. "one-to-one_bridge" for internal bridge tables) -- that is
    # genuine Category C content, not a derivable fact to cross-check, so
    # an explicit `type` is used as-is rather than validated.
    rel_type = user_rel.get("type", "many-to-one")
    rel = {"type": rel_type, "target": fk_target}
    # DP-R4-1: default labelField 'name' -- but only for a selectable
    # relation. A direct-attachment FK (`type: direct`) points at
    # `attachment`, which has no list/view page and thus no label to
    # resolve (get_direct_attachment_fk_props() never reads labelField);
    # defaulting one in here would silently attach a meaningless key that
    # no downstream code consumes.
    if rel_type != "direct":
        label_field = user_rel.get("labelField", "name")
        rel["labelField"] = label_field
    for key, value in user_rel.items():
        if key in ("target", "type", "labelField"):
            continue
        rel[key] = value
    return rel


def derive_raw_entity(
    model: PrismaModel,
    fields_spec: dict,
    prisma_enums: dict | None = None,
) -> dict:
    """Reconstruct the legacy raw-entity dict for `model`.

    `fields_spec` is the new user_schema.yaml entity's `fields:` map (dict
    of field_name -> override dict, in declaration order -- Python dicts
    preserve insertion order, which is relied on here to reproduce the
    original `properties:` key order for byte-identical generate.py output).
    """
    if "id" not in model.fields:
        raise SchemaDivergenceError(f"Prisma model '{model.name}' has no 'id' field")

    properties = {"id": {"type": "string", "pattern": _CUID_PATTERN}}
    required = ["id"]

    for field_name, overrides in fields_spec.items():
        prop = derive_property(model, field_name, overrides or {}, prisma_enums)
        properties[field_name] = prop
        pf = model.fields[field_name]
        # A field with a Prisma-declared default is usually not "required"
        # even if non-nullable at the DB level -- the default supplies the
        # value (e.g. permission.import, user.mfa_enabled, attachment.order).
        # Not universal though (attachment.type has @default(0) in Prisma
        # *and* is required in the legacy schema -- a real product
        # decision, not derivable), hence the `_required` override escape
        # hatch for exactly that kind of exception.
        forced_required = bool((overrides or {}).get("_required"))
        if forced_required or (not pf.nullable and not pf.has_default):
            required.append(field_name)

    return {"type": "object", "required": required, "properties": properties}
