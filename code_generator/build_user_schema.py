#!/usr/bin/env python3
"""Build the intermediate generator schema from a user-authored schema.

Stage 4 single-entity schema format (see docs/knowledge/schema-restructuring-build-order.md):
the `_detail` suffix is retired from the user-authored schema. Where Stage 3
required writing `role_detail:` (with the raw entity implicitly named
`role`), Stage 4 lets the user write the natural `role:` directly. The
machine-derived raw entity that used to occupy the unsuffixed name now
moves to a reserved `__`-prefixed name (`__role`) so it can never collide
with a user-chosen entity name.

This module reconstructs the *exact* legacy-shape intermediate schema
(same shape `code_generator/json_schema.yaml` had through Stage 2, modulo
the `__` rename below) so `generate.py` keeps working once Batch 2 teaches
it the new key convention:

  - For every user schema entity whose name IS a Prisma model AND that
    carries at least one Category D / view-level annotation
    (`_VIEW_LEVEL_CONFIG_KEYS` -- `x-generate`, `x-audit`,
    `x-relationships`, `x-search`, `x-custom-components`,
    `x-readonly-fields`, `x-filter-values`) -- a "paired"
    entity, e.g. `role` (was `role_detail`): the raw entity `__role` is
    synthesized from Prisma (`schema_deriver.derive_raw_entity`),
    Category C entity-level annotations (`x-import-key`, `x-display`,
    etc.) move from the user schema entry onto it, and the view entity
    `role` is reconstructed with an `allOf: [{$ref: __role}, {...}]`
    wrapper. The view's embed declarations (`required:`/`properties:` for
    many-to-many / many-to-one relations) are *not* re-derived -- Sec.7's
    own R4 table only classifies `x-relationships` (the relation
    existence + target) as data; the embed *shape* around it
    (`x-outputType`, which `required` entries apply, one-off structural
    exceptions like `commentable`'s plain Prisma back-relation with no
    `x-relationships` entry at all) is copied through verbatim from the
    user schema's own `required:`/`properties:` keys. This keeps the
    only-really-derivable part (Category A: the raw entity) the only part
    this module actually derives, which is what Sec.4's ~1,400-line/43%
    estimate is about in the first place.

    Whether an entity needs this raw/view split is decided by *content*
    (does it carry a view-level annotation?), not by name, because Stage 4
    entity names no longer carry a `_detail` marker to key off of. This is
    also what "normalizes" the one pre-Stage-4 anomaly on record
    (for example, `inventory_transaction`): a Prisma-model
    entity that had `x-generate` directly on what was nominally its "raw"
    entry now goes through the same split as every other paired entity.

  - For every user schema entity whose name IS a Prisma model with no
    view-level annotation ("standalone raw", e.g. `comment`, `reaction`):
    the entity is fully reconstructed the same way, with entity-level
    Category C annotations merged directly onto it (no separate view, no
    `__` prefix -- there is nothing to disambiguate it from).

  - Anything else (e.g. `setting`, a second view of the `user` model that
    is not itself a Prisma model) is a pass-through: copied verbatim,
    since it never had raw boilerplate of its own to eliminate.

Top-level file keys (`$schema`, `format-version`, `x-generator`, and the
annotation-type documentation blocks `x-pii`/`x-retention`/`x-mention`/
`x-gdpr-mode`/`x-import-key`) are generator meta-config, not per-entity
data -- they never duplicated anything in Prisma and are copied through
unchanged.

Entity-name validation (`_validate_entity_names`) runs before any of the
above: a user-authored entity name starting with the reserved `__` prefix,
or a Prisma-model-named entity that is itself written in the pass-through
(`allOf`-wrapper) shape, is rejected with a clear error rather than being
silently misinterpreted.
"""

from __future__ import annotations

import warnings
import argparse
import sys
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from schema_deriver import (
    SchemaDivergenceError,
    derive_raw_entity,
    parse_prisma_enums,
    parse_prisma_schema,
)

# Reserved prefix for machine-generated raw entities (Stage 4).
_RESERVED_RAW_PREFIX = "__"

# cmd_1076: dogfood-default-schema-read-as-real-schema guard. Fired twice
# in one day (2026-09-16, subtask_1071e/proj_g and subtask_1076a/proj_h):
# a consumer submodule's own code_generator/json_schema.yaml (this
# generator's dogfood default) got fed into generate-code instead of the
# consumer's real schema, because the npm script chain that runs `prj:sync`
# before generate-code was bypassed (e.g. `npm --prefix app-generator run
# generate-code` invoked directly, skipping the *consumer's* top-level
# wrapper script that prefixes `prj:sync &&`). A check placed inside
# prj_sync.py itself cannot catch this, because prj_sync.py is exactly the
# script that got skipped. This module is the one thing every real
# generate-code/cleanup/check-generated/validate-schema invocation already
# runs first (see each submodule npm script), so the guard lives here.


class DogfoodSchemaGuardError(Exception):
    """Raised when a consumer submodule appears to be building against its
    own dogfood-default schema instead of the consumer's synced one."""


def _is_git_submodule(project_root: Path) -> bool:
    """True iff project_root is checked out as a git submodule (of any
    superproject, including a worktree of that superproject) rather than
    a standalone repo. A worktree's own `.git` is also a file, but its
    gitdir target contains `.git/worktrees/<name>` with no `modules/`
    segment for *this* repo; a submodule's gitdir target always resolves
    through `.../modules/<name>` regardless of how many worktree layers
    sit above it (verified empirically against a range of live worktrees
    covering both standalone and submodule checkouts of this generator)."""
    git_path = project_root / ".git"
    if not git_path.is_file():
        return False
    try:
        content = git_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return "modules/" in content


def check_dogfood_schema_guard(user_schema_path: Path) -> None:
    """Fail closed if user_schema_path is this generator's own top-level
    code_generator/json_schema.yaml, this checkout is a consumer submodule,
    and the file has not actually been synced from the consumer's ../prj.

    Deliberately scoped to the literal top-level schema path only: this
    generator's own pytest fixtures (code_generator/tests/fixtures/*/
    json_schema.yaml) build against different, explicit paths and are
    never routed through this guard -- no env var needed to exempt them.
    Standalone dogfood checkouts (this generator's own top-level repo) are
    likewise exempt unconditionally, since `_is_git_submodule` is false
    for them.

    An explicit escape hatch (APP_GENERATOR_SKIP_DOGFOOD_SCHEMA_GUARD=1)
    exists for a genuine edge case this investigation did not anticipate;
    it is not needed for any of the legitimate flows verified so far.
    """
    import os

    project_root = Path(__file__).resolve().parent.parent
    canonical_schema = project_root / "code_generator" / "json_schema.yaml"
    try:
        if user_schema_path.resolve() != canonical_schema.resolve():
            return  # a fixture or other explicit path -- not in scope
    except OSError:
        return

    if os.environ.get("APP_GENERATOR_SKIP_DOGFOOD_SCHEMA_GUARD") == "1":
        return

    if not _is_git_submodule(project_root):
        return  # standalone dogfood checkout -- never blocked

    prj_dir = project_root.parent / "prj"
    if not prj_dir.is_dir():
        raise DogfoodSchemaGuardError(
            f"error: dogfood-schema guard (cmd_1076): {project_root} is a "
            "git submodule but no ../prj sibling directory was found at "
            f"{prj_dir}. Generating code now would silently use this "
            "generator's own dogfood-default schema instead of the "
            "consumer's real schema -- this exact bug produced a "
            "false-green gate twice on 2026-09-16 (subtask_1071e/proj_g, "
            "subtask_1076a/proj_h). Refusing to proceed (fail-closed). "
            "Run the consumer's own `generate-code` npm script from the "
            "consumer root (not `npm --prefix app-generator run "
            "generate-code` directly) so `prj:sync` runs first, or set "
            "APP_GENERATOR_SKIP_DOGFOOD_SCHEMA_GUARD=1 if this is "
            "deliberate."
        )

    prj_schema = prj_dir / "code_generator" / "json_schema.yaml"
    if not prj_schema.is_file():
        raise DogfoodSchemaGuardError(
            f"error: dogfood-schema guard (cmd_1076): {project_root} is a "
            f"git submodule with a ../prj sibling ({prj_dir}) but it has "
            f"no code_generator/json_schema.yaml at {prj_schema}. "
            "generate-code would use this generator's own dogfood-default "
            "schema instead of the consumer's real one. Refusing to "
            "proceed (fail-closed). Add the consumer's real schema at "
            "that path, or set APP_GENERATOR_SKIP_DOGFOOD_SCHEMA_GUARD=1 "
            "if this is deliberate."
        )

    if user_schema_path.read_bytes() != prj_schema.read_bytes():
        raise DogfoodSchemaGuardError(
            f"error: dogfood-schema guard (cmd_1076): {project_root} is a "
            f"git submodule, and {canonical_schema} does not match "
            f"{prj_schema} -- prj:sync has not run (or did not run "
            "against this ../prj) since the last change to either file. "
            "Generating code now would use a stale or dogfood-default "
            "schema. Run the consumer's own `generate-code` npm script "
            "from the consumer root (not `npm --prefix app-generator run "
            "generate-code` directly) so `prj:sync` runs first, or set "
            "APP_GENERATOR_SKIP_DOGFOOD_SCHEMA_GUARD=1 if this is "
            "deliberate."
        )


class UserSchemaError(Exception):
    """Raised when the user-authored schema itself is invalid: a reserved
    `__`-prefixed entity name, or a Prisma-model-named entity written in
    the pass-through (`allOf`-wrapper) shape. Distinct from
    `SchemaDivergenceError` (R5), which is about a field-level fact
    contradicting Prisma once an entity's shape is otherwise valid.
    """

# Matches the indent style already used throughout json_schema.yaml: a
# block sequence's `-` markers sit two spaces further in than their parent
# key (mapping=2, sequence=4, offset=2), not ruamel's default
# (mapping=2, sequence=2, offset=0).
_YAML_INDENT = {"mapping": 2, "sequence": 4, "offset": 2}

# Category C entity-level annotations that legacy format placed on the RAW
# entity, but the user schema now carries on the paired / standalone entry
# (Sec.7 R4 table). The builder copies these back onto the reconstructed
# raw entity so the intermediate schema is unchanged.
_ENTITY_LEVEL_DATA_KEYS = (
    "x-import-key",
    "x-bridge",
    "x-display",
    "x-internal",
    "x-approval",
    "x-approval-lines",
    "x-version-of",
    "x-write-locked-values",
    "x-ledger-source",
    "x-splittable",
    "x-reservation",
    "x-gdpr-mode",
    "x-self-only",
    "x-payment",
    "x-nav",
    "x-scheduled-task",
    "x-exclusive-parents",
)

# Category D: unchanged location, stay on the view entity as before. Also
# the content-based signal (`_has_view_level_config`) for whether an entity
# needs a raw/view split at all.
#
# `x-readonly-fields` moved here from `_ENTITY_LEVEL_DATA_KEYS` (cmd_874
# subtask_874d): copying it onto the shared raw entity meant one view's
# declaration leaked to every other view of the same raw model (e.g. a
# proxy view's readonly declaration would have applied to the raw model's
# other views too), since `build_context.py` reads the raw entity for it.
# It now stays on the view entity, and `build_context.py` reads the view's
# own definition — see that module for the read-side half of this fix.
# Contrast with per-property `x-readonly` (unchanged, still model/raw-wide
# by design — see `docs/knowledge/readonly-field-form-rendering.md`).
#
# `x-filter-values` (cmd_874/subtask_874f) is view-scoped for the same
# reason: a proxy view's row-restriction declaration must not leak onto
# other views sharing the same raw model. See build_context.py's
# `filter_values` read for the enforcement side.
_VIEW_LEVEL_CONFIG_KEYS = (
    "x-generate",
    "x-audit",
    "x-relationships",
    "x-search",
    "x-custom-components",
    "x-readonly-fields",
    "x-filter-values",
)


# Marks an entity that is not itself a Prisma model as another view of one.
_VIEW_OF_KEY = "x-view-of"


def _make_yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    # Long lines (e.g. long `description:` blocks) must not be reflowed.
    yaml.width = 4096
    yaml.indent(**_YAML_INDENT)
    return yaml


def _has_view_level_config(entry: dict) -> bool:
    """Whether `entry` carries at least one Category D / view-level
    annotation -- the content-based signal (Stage 4 has no `_detail`
    suffix to key off of) that decides whether a Prisma-model-named
    entity needs a raw/view split at all.
    """
    return any(key in entry for key in _VIEW_LEVEL_CONFIG_KEYS)


def _validate_entity_names(user_definitions: dict, prisma_models: dict) -> None:
    """Reject user schema entity names before any other processing (Sec.4
    of the design review). Two failure modes:

    1. A user-chosen entity name starts with the reserved `__` prefix --
       that namespace is reserved for this module's own synthesized raw
       entities and must never collide with a user-authored one.
    2. A user-chosen entity name matches a Prisma model name, but the
       entry is written in the pass-through/`allOf`-wrapper shape (as
       `setting` legitimately is for the *non*-model-named case). Such an
       entity would silently stop being a pass-through and instead be
       (mis)interpreted as that Prisma model's own raw/view pair,
       discarding the author's actual `allOf` intent.
    """
    for entity_key, raw_entry in user_definitions.items():
        entry = raw_entry or {}
        if entity_key.startswith(_RESERVED_RAW_PREFIX):
            raise UserSchemaError(
                f"ERROR: Entity name '{entity_key}' is reserved: the '__' "
                "prefix is used for machine-generated raw entities derived "
                "from Prisma models. Rename your entity to avoid the '__' "
                "prefix."
            )
        if "fields" in entry:
            raise UserSchemaError(
                f"ERROR: Entity '{entity_key}' has a top-level 'fields:' key, "
                "which is no longer supported: list its columns and relations "
                "together under 'properties:'. Run "
                "'python code_generator/migrate_fields_into_properties.py' "
                "to rewrite the schema."
            )
        if entity_key in prisma_models and _VIEW_OF_KEY in entry:
            raise UserSchemaError(
                f"ERROR: Entity '{entity_key}' is a Prisma model and cannot "
                f"carry '{_VIEW_OF_KEY}': that key marks an entity that is "
                "not a model as another view of one."
            )
        if entity_key not in prisma_models:
            if "allOf" in entry:
                raise UserSchemaError(
                    f"ERROR: Entity '{entity_key}' uses 'allOf', which is no "
                    "longer supported in the user schema: name the model it "
                    f"is a view of with '{_VIEW_OF_KEY}: <model>' instead."
                )
            view_of = entry.get(_VIEW_OF_KEY)
            if view_of is None:
                raise UserSchemaError(
                    f"ERROR: Entity '{entity_key}' is not a Prisma model and "
                    f"has no '{_VIEW_OF_KEY}'. Rename it to a Prisma model "
                    f"name, or add '{_VIEW_OF_KEY}: <model>' to make it a "
                    "view of one."
                )
            if view_of not in prisma_models or view_of not in user_definitions:
                raise UserSchemaError(
                    f"ERROR: Entity '{entity_key}' declares "
                    f"'{_VIEW_OF_KEY}: {view_of}', but '{view_of}' is not "
                    "both a Prisma model and an entity of this schema."
                )
        if entity_key in prisma_models and "allOf" in entry:
            raise UserSchemaError(
                f"ERROR: Entity '{entity_key}' in user schema is "
                f"interpreted as the view definition for Prisma model "
                f"'{entity_key}'. If you intend a different entity, rename "
                "it or the Prisma model."
            )


def _is_relation_field(pf, prisma_models: dict) -> bool:
    """Whether Prisma field `pf` is a relation (object or back-relation list)
    rather than a scalar/enum column. A back-relation list has
    `is_relation_object=False` but its type is a model name, so the type is
    what decides -- never the shape of the user's entry.
    """
    return pf.is_relation_object or pf.prisma_type in prisma_models


def _ref_target(entry) -> str | None:
    """Entity name a relation entry embeds, via `$ref` or `items.$ref`."""
    if not isinstance(entry, dict):
        return None
    ref = entry.get("$ref") or (entry.get("items") or {}).get("$ref")
    if isinstance(ref, str) and ref.startswith("#/definitions/"):
        return ref[len("#/definitions/"):]
    return None


def _check_relation_entry(
    entity_key: str,
    prop_name: str,
    prop,
    pf,
    user_definitions: dict,
) -> None:
    """Early checks on a relation entry: it must not carry `x-relationship`
    (that annotation belongs on the `<name>_id` column), and the entity its
    `$ref` embeds must be the model Prisma relates it to.
    """
    if isinstance(prop, dict) and "x-relationship" in prop:
        raise UserSchemaError(
            f"ERROR: '{entity_key}.{prop_name}' is a relation, so it cannot "
            "carry 'x-relationship': put that annotation on the foreign-key "
            "column ('<relation>_id') instead."
        )
    target = _ref_target(prop)
    if target is None:
        return
    resolved = (user_definitions.get(target) or {}).get(_VIEW_OF_KEY, target)
    if resolved != pf.prisma_type:
        raise UserSchemaError(
            f"ERROR: '{entity_key}.{prop_name}' embeds '{target}', but "
            f"Prisma relates it to '{pf.prisma_type}'."
        )


def _split_properties(
    entity_key: str,
    entry: dict,
    model: "PrismaModel",
    prisma_models: dict,
    user_definitions: dict,
) -> dict:
    """Split the unified `properties:` of `entry` into the two inputs the rest
    of the builder consumes: column specs (`fields`) for Prisma scalar/enum
    columns and relation embeds (`properties`) for relations.

    Each entry is classified by asking Prisma what the field is, never by the
    entry's own shape (a scalar may carry `type:`, a relation may omit
    `$ref`). Order within each group is the written order. A name Prisma does
    not know is an error.
    """
    props = entry.get("properties")
    if not props:
        return entry
    columns: dict = {}
    relations: dict = {}
    for prop_name, prop in props.items():
        pf = model.fields.get(prop_name)
        if pf is None:
            raise UserSchemaError(
                f"ERROR: '{entity_key}.{prop_name}' is not a field of Prisma "
                f"model '{model.name}'."
            )
        if _is_relation_field(pf, prisma_models):
            _check_relation_entry(entity_key, prop_name, prop, pf, user_definitions)
            relations[prop_name] = prop
        else:
            columns[prop_name] = prop if prop is not None else {}
    rebuilt: dict = {}
    for key, value in entry.items():
        if key == "properties":
            if columns:
                rebuilt["fields"] = columns
            if relations:
                rebuilt["properties"] = relations
        else:
            rebuilt[key] = value
    return rebuilt


def _build_view_of(
    entity_key: str,
    entry: dict,
    prisma_models: dict,
    user_definitions: dict,
) -> dict:
    """Rebuild the `allOf` wrapper of an entity that declares `x-view-of: K`.

    The `$ref` points at `K` (the canonical view), never at `__K`: a proxy that
    referenced the raw entity would be taken for the model's own canonical
    screen. The intermediate shape is unchanged, so downstream `allOf` walkers
    need no change.
    """
    model_key = entry[_VIEW_OF_KEY]
    model = prisma_models[model_key]
    props = entry.get("properties") or {}
    for prop_name, prop in props.items():
        pf = model.fields.get(prop_name)
        if pf is None:
            raise UserSchemaError(
                f"ERROR: '{entity_key}.{prop_name}' is not a field of Prisma "
                f"model '{model_key}'."
            )
        if not _is_relation_field(pf, prisma_models):
            raise UserSchemaError(
                f"ERROR: '{entity_key}.{prop_name}' is a column of "
                f"'{model_key}'. A view of a model declares relation embeds "
                "only; columns cannot be overridden per view."
            )
        _check_relation_entry(entity_key, prop_name, prop, pf, user_definitions)
    first = CommentedMap({"$ref": DoubleQuotedScalarString(f"#/definitions/{model_key}")})
    # Blank lines and comments after a one-branch view hang off its `$ref` key.
    trailing = getattr(entry, "ca", None) and entry.ca.items.get(_VIEW_OF_KEY)
    if trailing and trailing[2] is not None and "required" not in entry and "properties" not in entry:
        first.ca.items["$ref"] = [None, None, trailing[2], None]
    allof: list = [first]
    if "required" in entry or "properties" in entry:
        second: dict = {"type": "object"}
        if "required" in entry:
            second["required"] = entry["required"]
        if "properties" in entry:
            second["properties"] = entry["properties"]
        allof.append(second)
    out: dict = {}
    for key, value in entry.items():
        if key == _VIEW_OF_KEY:
            out["allOf"] = allof
        elif key not in ("required", "properties"):
            out[key] = value
    return out


def _auto_infer_fk_fields(entry: dict, model: "PrismaModel") -> dict:
    """Infer FK scalar fields from relation object declarations in properties:.

    When the user schema declares a relation object in properties: (e.g.
    'role: {$ref: "#/definitions/role"}') and omits the corresponding FK
    scalar from fields: (e.g. 'role_id'), this function reads the Prisma
    model's relation_fk_fields to auto-add the missing FK scalars with a
    default 'x-relationship: {}' annotation.

    Only adds columns NOT already present in fields:, so explicit
    overrides in fields: always take precedence (e.g. role_id with
    x-ui width annotation can still be declared explicitly).
    """
    fields_spec: dict = dict(entry.get("fields") or {})
    for prop_name in (entry.get("properties") or {}):
        pf = model.fields.get(prop_name)
        if pf is None or not pf.is_relation_object:
            continue
        for fk_col in pf.relation_fk_fields:
            if fk_col not in fields_spec:
                fields_spec[fk_col] = {"x-relationship": {}}
    return fields_spec


class _AmbiguousParentFk(Exception):
    pass


def _structural_parent_fk(parent_model: "PrismaModel", prop_name: str, prisma_models: dict):
    """Name the child column that links an embedded child back to its parent.

    The parent's own declaration of the child (a list relation field on its
    Prisma model) is paired with the child's relation-object field that
    points back at the parent: by relation name when the list side carries
    one, otherwise the single unnamed back-reference. Returns the FK column
    names, None when the child has no FK-bearing back-reference, and raises
    _AmbiguousParentFk when several match (never guessed from column names).
    """
    list_field = parent_model.fields.get(prop_name)
    if list_field is None or not list_field.is_list:
        return None
    child_model = prisma_models.get(list_field.prisma_type)
    if child_model is None:
        return None
    candidates = [
        f for f in child_model.fields.values()
        if f.is_relation_object and not f.is_list
        and f.prisma_type == parent_model.name
        and f.relation_fk_fields
        and f.relation_name == list_field.relation_name
    ]
    if len(candidates) == 1:
        return list(candidates[0].relation_fk_fields)
    if len(candidates) > 1:
        raise _AmbiguousParentFk
    return None  # no FK-bearing back-reference (many-to-many, polymorphic): nothing to name


def _annotate_parent_fks(entry: dict, entity_key: str, prisma_models: dict) -> dict:
    """Return `entry` with `x-parent-fk` added to each embedded-child array
    property whose structural parent FK column the Prisma schema names.

    A Prisma list relation to a child that cannot be paired unambiguously is
    left unannotated and reported, so the generator's fallback is never a
    silent one.
    """
    props = entry.get("properties")
    parent_model = prisma_models.get(entity_key)
    if not props or parent_model is None:
        return entry
    new_props = dict(props)
    changed = False
    for prop_name, prop in props.items():
        if not isinstance(prop, dict) or prop.get("type") != "array":
            continue
        if not (prop.get("items") or {}).get("$ref"):
            continue
        pf = parent_model.fields.get(prop_name)
        if pf is None or not pf.is_list or pf.prisma_type not in prisma_models:
            continue
        try:
            fk_cols = _structural_parent_fk(parent_model, prop_name, prisma_models)
        except _AmbiguousParentFk:
            warnings.warn(
                f"'{entity_key}.{prop_name}': cannot tell which column of "
                f"'{pf.prisma_type}' is the structural parent FK from the Prisma "
                f"relation; falling back to the column-name convention "
                f"('{entity_key}_id'). Name the relation on both sides to make it explicit.",
                stacklevel=2,
            )
            continue
        if fk_cols is None:
            continue
        new_props[prop_name] = {**prop, "x-parent-fk": fk_cols}
        changed = True
    return {**entry, "properties": new_props} if changed else entry


def _check_required_to_one_relation(entity_key: str, name: str, model: "PrismaModel") -> None:
    """Check a to-one relation (many-to-one or one-to-one) named in `required:`.

    Whether such a relation is required is decided by the nullability of its
    foreign key column in Prisma, so a `required:` entry can only agree with
    it or contradict it. A relation whose foreign key is nullable (or that has
    no foreign key on this side, as the inverse side of a one-to-one) cannot be
    guaranteed present, so the entry is an error. A relation whose foreign key
    is already NOT NULL makes the entry redundant, which is only a warning.
    Array relations are not checked here.
    """
    pf = model.fields.get(name)
    if pf is None or pf.is_list or not pf.is_relation_object:
        return
    fk_cols = [model.fields[c] for c in pf.relation_fk_fields if c in model.fields]
    if not fk_cols or any(c.nullable for c in fk_cols):
        why = (
            "has no foreign key column on this model"
            if not fk_cols
            else "has a nullable foreign key column "
            f"({', '.join(c.name for c in fk_cols if c.nullable)})"
        )
        raise UserSchemaError(
            f"ERROR: '{entity_key}.required' names '{name}', a to-one relation "
            f"that {why}, so Prisma does not require it. Remove '{name}' from "
            "'required:', or make the foreign key column non-nullable in "
            "prisma/schema.prisma."
        )
    warnings.warn(
        f"'{entity_key}.required' names '{name}', which is already required "
        f"because its foreign key column ({', '.join(c.name for c in fk_cols)}) "
        "is NOT NULL in Prisma. Remove the redundant entry.",
        stacklevel=2,
    )


def _check_required_names(
    entity_key: str,
    entry: dict,
    model: "PrismaModel",
    prisma_models: dict,
) -> None:
    """Reject entity-level `required:` names that are not relation embeds.

    `required:` lists relation embeds only. A column's required-ness always
    comes from Prisma (non-nullable with no default) or from
    `fields.<name>._required`, so naming a column here is a second, silent
    route to the same result. Call this on an entry whose `properties:` has
    already been split, so `properties:` holds the relation embeds only.
    """
    names = entry.get("required")
    if not names:
        return
    embeds = entry.get("properties") or {}
    for name in names:
        if name in embeds:
            _check_required_to_one_relation(entity_key, name, model)
            continue
        pf = model.fields.get(name)
        if pf is not None and not _is_relation_field(pf, prisma_models):
            raise UserSchemaError(
                f"ERROR: '{entity_key}.required' names '{name}', which is a "
                f"column of Prisma model '{model.name}'. 'required:' lists "
                "relation embeds only; a column is required when Prisma makes "
                "it non-nullable without a default, or when it sets "
                f"'_required: true' under 'properties.{name}'."
            )
        raise UserSchemaError(
            f"ERROR: '{entity_key}.required' names '{name}', which is not a "
            f"relation embed declared under '{entity_key}.properties'."
        )


def _build_raw_and_view(
    entity_key: str,
    entry: dict,
    prisma_models: dict,
    prisma_enums: dict | None = None,
):
    _check_required_names(entity_key, entry, prisma_models[entity_key], prisma_models)
    fields_spec = _auto_infer_fk_fields(entry, prisma_models[entity_key])
    raw = derive_raw_entity(prisma_models[entity_key], fields_spec, prisma_enums)

    for key in _ENTITY_LEVEL_DATA_KEYS:
        if key in entry:
            raw[key] = entry[key]

    view: dict = {}
    for key in _VIEW_LEVEL_CONFIG_KEYS:
        if key in entry:
            view[key] = entry[key]

    allof: list = [{"$ref": f"#/definitions/{_RESERVED_RAW_PREFIX}{entity_key}"}]
    if "required" in entry or "properties" in entry:
        allof_second: dict = {"type": "object"}
        if "required" in entry:
            allof_second["required"] = entry["required"]
        if "properties" in entry:
            allof_second["properties"] = entry["properties"]
        allof.append(allof_second)
    view["allOf"] = allof

    return raw, view


def _build_standalone_raw(
    entity_key: str,
    entry: dict,
    prisma_models: dict,
    prisma_enums: dict | None = None,
) -> dict:
    _check_required_names(entity_key, entry, prisma_models[entity_key], prisma_models)
    fields_spec = _auto_infer_fk_fields(entry, prisma_models[entity_key])
    raw = derive_raw_entity(prisma_models[entity_key], fields_spec, prisma_enums)
    for key, value in entry.items():
        if key == "fields":
            continue
        if key == "required":
            # Union with the derived list, as a paired entity does: a bare
            # `raw[key] = value` dropped the derived `id` (and every
            # column Prisma makes required) from a standalone entity.
            raw["required"] = list(raw.get("required") or []) + [
                n for n in value if n not in (raw.get("required") or [])
            ]
            continue
        if key == "properties":
            # Merge, don't replace (cmd_883/subtask_883h): a standalone
            # entity (no _VIEW_LEVEL_CONFIG_KEYS) can declare its own
            # `properties:` for relation embeds (e.g. attachment's
            # `organization: {$ref: ...}`) alongside `fields:`. A bare
            # `raw[key] = value` here clobbered derive_raw_entity's
            # scalar properties (id/type/name/... -- attachment.type's
            # enum included) with just the entry's relation-embed dict,
            # so any scalar lookup on the raw entity (e.g. generators.py's
            # attachment_type_ts()) silently lost the field and fell back
            # to its `number` default.
            raw.setdefault("properties", {}).update(value)
            continue
        raw[key] = value
    _drop_fk_relation_embeds(raw)
    return raw


def _drop_fk_relation_embeds(raw: dict) -> None:
    """Remove from a standalone entity the relation entries its own foreign keys already give.

    A standalone entity (an embedded or x-bridge child) keeps every entry in one
    `properties` map, where the generator reads each one as a column. A relation
    entry (`placed_step: {$ref: ...}`) next to its foreign key column with
    `x-relationship` (`placed_step_id`) is the usual declaration, but the FK already
    yields the relation (its include, its label, its type `placed_step?: Target`), so
    the entry would become a second, untyped `placed_step` column of the child: a
    duplicate property in the parent's types, a grid column, a required row field and
    a value written to Prisma (Issue #1466). The entry is dropped, with its name in
    `required` (the FK column's own nullability already decides that).

    Only a many-to-one foreign key: a one-to-one relation entry (for example a
    self-reference `reversal_of` beside `reversal_of_id`) keeps its own meaning.
    """
    props = raw.get("properties") or {}
    dropped = [
        name for name, defn in props.items()
        if isinstance(defn, dict) and "$ref" in defn and not defn.get("type")
        and isinstance(props.get(f"{name}_id"), dict)
        and isinstance(props[f"{name}_id"].get("x-relationship"), dict)
        and props[f"{name}_id"]["x-relationship"].get("type", "many-to-one") == "many-to-one"
    ]
    for name in dropped:
        del props[name]
    if dropped and raw.get("required"):
        raw["required"] = [n for n in raw["required"] if n not in dropped]


def build_intermediate_schema(
    user_schema: dict,
    prisma_models: dict,
    prisma_enums: dict | None = None,
) -> dict:
    """Reconstruct the legacy-shape intermediate schema dict (Sec.5 R2)."""
    out: dict = {}
    for top_key, top_value in user_schema.items():
        if top_key != "definitions":
            out[top_key] = top_value

    out["definitions"] = {}
    user_definitions = user_schema.get("definitions") or {}

    _validate_entity_names(user_definitions, prisma_models)

    for entity_key, raw_entry in user_definitions.items():
        entry = raw_entry or {}
        if entity_key in prisma_models:
            entry = _split_properties(
                entity_key, entry, prisma_models[entity_key], prisma_models, user_definitions
            )
        entry = _annotate_parent_fks(entry, entity_key, prisma_models)
        try:
            if entity_key in prisma_models and _has_view_level_config(entry):
                raw, view = _build_raw_and_view(entity_key, entry, prisma_models, prisma_enums)
                out["definitions"][f"{_RESERVED_RAW_PREFIX}{entity_key}"] = raw
                out["definitions"][entity_key] = view
            elif entity_key in prisma_models:
                out["definitions"][entity_key] = _build_standalone_raw(
                    entity_key, entry, prisma_models, prisma_enums
                )
            else:
                # Another view of a model (e.g. `setting`, a second view of
                # `user`): no raw entity of its own.
                out["definitions"][entity_key] = _build_view_of(
                    entity_key, entry, prisma_models, user_definitions
                )
        except SchemaDivergenceError as exc:
            raise SchemaDivergenceError(f"entity '{entity_key}': {exc}") from exc

    return out


# Sibling file of `user_schema_path` (cmd_438 Batch3): entities the
# framework ships as a documented default, so individual projects don't
# have to carry pure Prisma-bridge-table boilerplate (approvable,
# commentable, attachable) in their own schema.
_INTERNAL_SCHEMA_FILENAME = "json_schema_internal.yaml"


def _merge_internal_definitions(user_schema: dict, user_schema_path: Path, yaml: YAML) -> None:
    """Fill in framework-internal entities from `json_schema_internal.yaml`
    (sibling of `user_schema_path`) for any entity name the user schema does
    not already define. User definitions always win — this is a whole-entity
    override, not a deep merge — so a project that still defines e.g.
    `approvable` itself keeps behaving exactly as before. No internal file
    present is a no-op (pre-existing projects are unaffected).
    """
    internal_path = user_schema_path.parent / _INTERNAL_SCHEMA_FILENAME
    if not internal_path.is_file():
        return

    with internal_path.open("r", encoding="utf-8") as f:
        internal_schema = yaml.load(f) or {}
    internal_defs = internal_schema.get("definitions") or {}

    user_defs = user_schema.setdefault("definitions", {})
    for entity_key, entity_def in internal_defs.items():
        if entity_key not in user_defs:
            user_defs[entity_key] = entity_def


def build_user_schema(
    user_schema_path: Path, prisma_schema_path: Path, out_path: Path
) -> None:
    """Write `out_path` from `user_schema_path` (Stage 4: Prisma-driven derivation,
    `__`-prefixed synthesized raw entities).

    Raises FileNotFoundError if either input path does not exist.
    Raises UserSchemaError if the user schema itself is invalid (reserved
    `__` prefix, or a Prisma-model-named entity written as a pass-through).
    Raises SchemaDivergenceError (R5) if the user schema asserts a fact
    (e.g. an `x-relationship.target`) that contradicts what Prisma says.
    """
    if not user_schema_path.is_file():
        raise FileNotFoundError(f"user schema not found: {user_schema_path}")
    if not prisma_schema_path.is_file():
        raise FileNotFoundError(f"Prisma schema not found: {prisma_schema_path}")

    yaml = _make_yaml()
    with user_schema_path.open("r", encoding="utf-8") as f:
        user_schema = yaml.load(f)

    _merge_internal_definitions(user_schema, user_schema_path, yaml)

    prisma_models = parse_prisma_schema(prisma_schema_path)
    prisma_enums = parse_prisma_enums(prisma_schema_path)
    intermediate = build_intermediate_schema(user_schema, prisma_models, prisma_enums)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        yaml.dump(intermediate, f)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build the intermediate generator schema "
            "(.generated/json_schema.yaml) from a user-authored schema."
        )
    )
    parser.add_argument("user_schema", type=Path, help="Path to user_schema.yaml")
    parser.add_argument(
        "prisma_schema", type=Path, help="Path to prisma/schema.prisma"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="Output path for the intermediate schema"
    )
    args = parser.parse_args(argv)

    try:
        check_dogfood_schema_guard(args.user_schema)
    except DogfoodSchemaGuardError as exc:
        print(str(exc), file=sys.stderr)
        return 4

    try:
        build_user_schema(args.user_schema, args.prisma_schema, args.out)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except SchemaDivergenceError as exc:
        print(f"error: schema divergence (R5): {exc}", file=sys.stderr)
        return 2
    except UserSchemaError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
