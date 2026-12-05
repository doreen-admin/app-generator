"""
build_context.py — Central context builder.

Every generator calls build_context(entity, schema) and gets back a single
dict with all pre-computed values.  Templates only iterate / conditionally
render; they do not do string arithmetic.
"""

from helpers.naming import (
    to_camel_case, to_pascal_case, to_pascal_case_from_var,
    to_title_case, safe_var_name, singularize,
)
from helpers.type_mapping import get_ts_type
from helpers.string_limits import is_length_checked_string, string_max_length
from helpers.schema_helpers import (
    filter_fields, get_parent_relationships, get_detail_relation_name,
    is_optional_fk_to_parent, get_parent_fk_props, resolve_parent_fk_props, get_one_to_one_rels,
    get_detail_ref_rels, get_flatten_rels, get_approval_lines_props,
    derive_text_fields, derive_searchable_relation_fields,
    derive_cross_entity_searchable_fields, derive_searchable_integer_fields,
    get_internal_bridge_fk_prop_names,
    get_entity_properties, get_self_only_flags, get_inline_create_targets,
    derive_write_locked_values,
    derive_write_locked_values_for_view,
    get_direct_attachment_fk_props,
    get_write_only_field_names,
    is_write_only_prop,
    child_has_own_write_capability,
    derive_approval_legal_transition_edges,
    resolve_approval_submit_on,
    resolve_set_fields,
)
from keys import x_approval as approval_key
from version_of import version_of_entities, version_of_for
from payment_config import PAYMENT_PRICE_ID_FIELD
from helpers.label_field import build_label_expression, label_parts, render_prisma_include, resolve_label_paths
from helpers.bridge_direction import (
    collect_parent_bridge_fk_props, bridge_names,
)
from helpers.state_machine_parser import parse_state_machine_diagram, ParseError
from pathlib import Path
import copy
import json
import re
import warnings

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_EXCLUDE_FIELDS = {'created_at', 'updated_at'}
# Entities whose writes change what getModelPermissions() returns: roles, the
# permission rows, and the user's role membership. The generated service layer
# drops the per-process permission cache after each of their writes commit.
PERMISSION_CACHE_MODELS = frozenset({'role', 'permission', 'user'})
# Entities whose rows own API keys (Issue #1397; the keys are api_key rows since
# Issue #1124). Deleting a row through the generated service drops its keys from
# the per-process API key cache (lib/api-auth.ts) once the delete commits, as
# anonymizeUser() and a key revocation already do.
API_KEY_CACHE_MODELS = frozenset({'user'})
# Entities whose update can take a role away from a user (user.roles, role.users).
# The generated update removes, in the same transaction, the association of an
# API key with a role its user no longer holds (Issue #1124,
# lib/api-key-scope.ts pruneStaleApiKeyRoles()). Value: the argument naming the
# updated row -- the user whose keys, or the role whose keys, are checked.
API_KEY_ROLE_PRUNE_MODELS = {'user': 'userIds', 'role': 'roleIds'}
_EXCLUDE_ID_TS  = {'id', 'created_at', 'updated_at', 'creator_id'}
_SCALAR_TYPES   = {'string', 'integer', 'number', 'boolean'}

# Parsed Prisma models (schema_deriver.parse_prisma_schema() output), for
# Prisma-only facts that can never be answered from the JSON schema alone.
# creator_id/updater_id are a case in point (subtask_892d GAP1): every
# *top-level* x-generate entity is assumed to carry them unconditionally
# (service.ts.jinja2 hardcodes `creator_id: actorId, updater_id: actorId,`
# on its own add/update), but a §7.1 raw-inline-child is NOT guaranteed to
# (the dashboard_widget precedent has neither) -- audit columns are
# deliberately never a JSON-schema `fields:` entry (they're always
# server-set), so child_props_dict (build_user_schema.py-derived) can never
# answer "does this child model actually have them" on its own. Mirrors the
# existing generators_test.py set_prisma_uniques() pattern -- populated by
# set_prisma_models() before build_context() runs for any entity.
_prisma_models: dict = {}


def set_prisma_models(models: dict) -> None:
    """Register the parsed Prisma models (schema_deriver.parse_prisma_schema()
    output) for Prisma-only-fact lookups (e.g. child audit-field presence)."""
    global _prisma_models
    _prisma_models = models or {}


def _model_has_audit_fields(model_name: str) -> bool:
    """True when `model_name`'s Prisma model declares both creator_id and
    updater_id columns."""
    pm = _prisma_models.get(model_name)
    return bool(pm and 'creator_id' in pm.fields and 'updater_id' in pm.fields)


def _raw_def(entity_name: str, schema: dict) -> dict:
    """Resolve a bare/view model name to its raw entity dict — scalar/FK
    properties, x-gdpr-mode, x-display etc. all live on the raw
    ('__'-prefixed) entity, not the view. Falls back to the bare view for
    entities with no raw counterpart (e.g. 'setting', which proxies the
    'user' view instead of having its own raw twin).

    NOTE: `x-readonly-fields` and `x-filter-values` are entity-level
    annotations that do NOT live here (cmd_874 subtask_874d/874f) — they
    stay on the view entity itself so one view's declaration can't leak to
    every other view of the same raw model. Read them from
    `schema['definitions'][definition_key]` instead; see `build_context()`'s
    `_ro_from_entity` / `_filter_values_raw`.
    """
    defs = schema.get('definitions', {})
    return defs.get(f'__{entity_name}', {}) or defs.get(entity_name, {})


def _entity_decimal_deep(entity_name: str, schema: dict, _visited: frozenset = frozenset()) -> bool:
    """True if `entity_name` itself has a Decimal-backed scalar column, or
    any many-to-one/one-to-one/one-to-many relation it embeds carries one,
    at any nesting depth (cmd_711f).

    getters.ts's decimal_display_columns only stringifies an entity's OWN
    scalar Decimal columns before they cross the Server-to-Client Component
    boundary. A Decimal column reached through an *embedded relation*
    (e.g. asn_line.purchase_order_line.unit_price, or a to-many child list
    such as purchase_order.purchase_order_lines[].unit_price) is untouched
    by that check and reaches the client as a raw decimal.js instance,
    which React cannot serialize — TS2322 at build time. This walks the
    relation graph recursively (m2o/o2o via get_parent_relationships, o2m
    via the entity-level x-relationships children) so a relation embed at
    any depth is caught, not just the immediate target's own fields.

    _visited guards against a cycle (e.g. a self-referential parent FK)
    recursing forever; it is never meant to be passed by callers.
    """
    if entity_name in _visited:
        return False
    _visited = _visited | {entity_name}

    raw = _raw_def(entity_name, schema)
    for v in raw.get('properties', {}).values():
        if isinstance(v, dict) and v.get('_prisma_decimal_type'):
            return True

    for r in get_parent_relationships(raw, schema):
        if _entity_decimal_deep(r['target'], schema, _visited):
            return True

    view = schema.get('definitions', {}).get(entity_name, {})
    for rel_info in (view.get('x-relationships') or {}).values():
        target = rel_info.get('target')
        if target and _entity_decimal_deep(target, schema, _visited):
            return True

    return False


def _is_scalar_prop(prop: dict) -> bool:
    """True for plain scalar fields safe to filter/sort on (no relations, arrays, objects)."""
    t = prop.get('type')
    if isinstance(t, list):
        return any(x in _SCALAR_TYPES for x in t)
    return t in _SCALAR_TYPES


def _get_actual_type(defn: dict) -> str | None:
    t = defn.get('type')
    if isinstance(t, list):
        return next((x for x in t if x != 'null'), None)
    return t


def get_uri_kind(prop: dict) -> str | None:
    """Return the uri kind for a format:uri property. Default is 'image'.

    'file' is a URL-string field like 'image' (a plain string, not an
    attachment FK) for a non-image file (e.g. a document link): it is
    rendered as an editable URL field and a link, never as an <img>. Files
    are uploaded only through the attachment fields (bridge or direct FK),
    which store an attachment record and serve it from /api/attachments/<id>.
    """
    if prop.get('format') != 'uri':
        return None
    kind = prop.get('x-uri-kind', 'image')
    if kind not in ('image', 'link', 'file'):
        raise ValueError(f"x-uri-kind must be 'image', 'link', or 'file', got: {kind!r}")
    return kind


def _is_nullable(defn: dict) -> bool:
    t = defn.get('type')
    return isinstance(t, list) and 'null' in t


# A nullable plain-text field written as '' (an empty-but-not-cleared
# client value -- a blank text input, an omitted-then-defaulted FormData
# read, a JSON body that sends "" instead of null) must persist as NULL,
# the same as if the field had never been set at all. Two writes of "no
# value" that land as two different DB values (NULL vs '') silently break
# any later equality-match against the column (e.g. a find-or-create
# unique-compound-key lookup keyed in part on this field never matches a
# row saved the other way -- confirmed root cause of a duplicate-row
# incident on goods_receipt_line.lot_number, traced to inventory's
# @@unique([..., lot_number, ...]) never matching an existing NULL row
# against a freshly-'' one).
#
# Scoped narrowly to a PLAIN nullable string column -- not date/time
# (format set), not Decimal (_prisma_decimal_type), not a Prisma
# nativeEnum (_prisma_native_enum_type, where '' isn't a valid member to
# begin with and this cast would be a no-op at best). A non-nullable
# string field is deliberately untouched -- '' is a legitimate, distinct
# value there (an entity requiring the field to be present, just possibly
# blank), never a stand-in for "absent".
def _is_nullable_plain_string(defn: dict) -> bool:
    if not _is_nullable(defn):
        return False
    t = defn.get('type')
    types = t if isinstance(t, list) else [t]
    if 'string' not in types:
        return False
    if defn.get('format'):
        return False
    if defn.get('_prisma_decimal_type') or defn.get('_prisma_native_enum_type'):
        return False
    return True


def _normalized_value_expr(prop: str, var_name: str, defn: dict) -> str:
    """The write-side expression for one field's `data: {...}` entry --
    `var_name` untouched, or (for a nullable plain-text field only)
    `var_name === '' ? null : var_name` so an empty string never reaches
    the DB as a value distinct from NULL. See _is_nullable_plain_string.

    A write-only field (is_write_only_prop -- password, api_key, ...) takes
    a different empty-string rule: `undefined`, not `null`, and Prisma
    omits an `undefined` data entry entirely rather than writing SQL NULL
    (app-generator#576). The upsert-only form component for a write-only
    field never receives the persisted value on any read path (that is the
    point of write-only), so its client-side state -- and therefore this
    var_name -- starts at '' on every load and stays '' unless the user
    takes an explicit action to supply a new value (verify+set a new
    password, generate a new api_key). '' here is never the client
    reporting a real observed blank, the way it can be for an ordinary
    nullable string field -- it is indistinguishable from "field never
    touched". Treating it as "clear to NULL" (the _is_nullable_plain_string
    rule) means every update that does not touch the field wipes it,
    independent of what the user actually changed -- confirmed empirically
    (subtask_1068a): a plain Save with zero field changes reset an admin's
    password to NULL, breaking that account's credentials login outright.
    Skipping the write (Prisma's `undefined`-omits-the-key behavior)
    preserves the existing column value instead, which is the only
    reading consistent with there being no explicit "clear this" action
    exposed by either the password or api_key form component.
    """
    if is_write_only_prop(defn):
        return f"{var_name} === '' ? undefined : {var_name}"
    if _is_nullable_plain_string(defn):
        return f"{var_name} === '' ? null : {var_name}"
    return var_name


def is_select_like_field(defn: dict) -> bool:
    """True for fields rendered via AppFieldSelect / a MUI Autocomplete that
    cypress drives with cy.clearAutocomplete(): enum_integer, enum_string
    (nativeEnum or plain), and entity_select.

    Shared by validation_context.py (form + service required-field checks)
    and generators_test.py (spec generation's 3.2 "clear optional data"
    field selection) so both agree on which fields can legally be cleared
    (cmd_472/R-2, R-2a).
    """
    actual = _get_actual_type(defn)
    if actual in ('integer', 'number') and isinstance(defn.get('enum'), list):
        return True
    if actual == 'string' and defn.get('x-entity-select'):
        return True
    if actual == 'string' and isinstance(defn.get('enum'), list):
        return True
    return False


def is_forced_required_field(defn: dict) -> bool:
    """True when a select-like field must be treated as required for
    validation/spec-generation purposes even though json_schema `required:`
    omits it.

    A select-like field can carry a Prisma `@default(...)` (so schema_deriver
    leaves it out of `required:` -- the default supplies a value on create)
    while remaining non-nullable at the DB level, e.g.
    `status RoomStatus @default(available)`. Clearing it on edit produces
    neither a legal null nor a legal enum value, so both the client
    validator and the generated "clears optional data" spec must treat it
    as required (cmd_472/R-2, R-2a).
    """
    return is_select_like_field(defn) and not _is_nullable(defn)


def _normalize_kind(defn: dict) -> str:
    actual = _get_actual_type(defn)
    fmt = defn.get('format')
    if actual == 'string' and fmt in ('date', 'date-time', 'time'):
        return 'date'
    if actual in ('integer', 'number'):
        return 'number'
    if actual == 'boolean':
        return 'boolean'
    if actual == 'string':
        return 'string'
    return 'other'


def _is_date_field(defn: dict) -> bool:
    return _get_actual_type(defn) == 'string' and defn.get('format') in ('date', 'date-time', 'time')


def _prisma_indexed_columns(model_name: str) -> set | None:
    """Columns of `model_name` an index serves on their own (PrismaModel.
    indexed_columns(): `@id`, `@unique`, leftmost of `@@unique`/`@@index`),
    or None when no Prisma model is registered for it (a unit test that calls
    build_context() without set_prisma_models(); generate.py always
    registers the parsed schema.prisma first)."""
    pm = _prisma_models.get(model_name)
    return pm.indexed_columns() if pm is not None else None


def _searchable_columns(model_name: str, columns: list, props: dict) -> list:
    """Issue #901 (design Rules 1-3): the columns of `columns` the list may
    sort and filter by.

      1. an enum- or boolean-typed column, indexed or not (the Issue #726
         exemption; the list query's statement timeout bounds a scan on one);
      2. a relation label column another entity reads through (Issue #900) --
         validate_prisma_indexes() already refused generation unless it has an
         index, so rule 3 covers it;
      3. any other column only when schema.prisma gives it an index of its own
         (`@id`, `@unique`, or the leftmost column of an `@@unique` / B-tree
         `@@index`).

    `created_at` / `updated_at` are DateTime columns and follow rule 3.
    Without a registered Prisma model nothing is narrowed (see
    _prisma_indexed_columns)."""
    indexed = _prisma_indexed_columns(model_name)
    if indexed is None:
        return list(columns)
    return [
        c for c in columns
        if c in indexed or _column_filter_kind(props.get(c, {})) in ('enum', 'boolean')
    ]


# Prisma column types a label part cannot be (Issue #1464): the list's filter
# and sort have no way to read them.
_UNSUPPORTED_LABEL_PRISMA_TYPES = frozenset({'Json', 'Bytes'})


def _check_label_path(where: str, target: str, path: str) -> bool:
    """Check one labelField path against schema.prisma (Issue #1459): every
    segment but the last must be a to-one relation field of the model reached
    so far, and the last a column of the final model, of a type a label part
    may have (not Json / Bytes, Issue #1464). Raises ValueError otherwise.

    Returns False when the path is one column that the target's Prisma model
    does not have (a virtual label column): the relation is then not
    filterable. Returns True when the path checks out, or when the FK's target
    has no registered Prisma model (a unit test without set_prisma_models();
    generate.py registers every model of schema.prisma)."""
    segments = path.split('.')
    if any(not s for s in segments):
        raise ValueError(f"{where}: empty segment in the labelField path '{path}'.")
    if target not in _prisma_models:
        return True
    current = target
    for i, segment in enumerate(segments):
        pm = _prisma_models.get(current)
        if pm is None:
            raise ValueError(f"{where}: no Prisma model '{current}' to resolve segment '{segment}'.")
        field = pm.fields.get(segment)
        if field is None:
            if len(segments) == 1:
                warnings.warn(
                    f"{where}: the label column '{current}.{segment}' is not a column of the Prisma model; "
                    "the relation is not filterable or sortable by its label."
                )
                return False
            raise ValueError(f"{where}: Prisma model '{current}' has no field '{segment}'.")
        if i < len(segments) - 1:
            if not field.is_relation_object:
                raise ValueError(
                    f"{where}: '{current}.{segment}' is a column, not a relation; only the last segment "
                    "of a dotted labelField may be a column."
                )
            if field.is_list:
                raise ValueError(
                    f"{where}: '{current}.{segment}' is a to-many relation; every hop of a dotted "
                    "labelField must be a to-one relation."
                )
            current = field.prisma_type
        else:
            if field.is_relation_object:
                raise ValueError(
                    f"{where}: the last segment '{current}.{segment}' is a relation; it must be a column."
                )
            if field.prisma_type in _UNSUPPORTED_LABEL_PRISMA_TYPES:
                raise ValueError(
                    f"{where}: the label column '{current}.{segment}' is {field.prisma_type}; a list cannot "
                    "filter or sort by it. Label a relation by text, enum, number, decimal, boolean or "
                    "date / time columns."
                )
    return True


def _relation_label_parts(model_name: str, prop_name: str, target: str, label_field, schema: dict) -> list | None:
    """The parts of the label a relation display column filters and sorts by
    (`RELATION_FILTER_FIELDS` / the dashboard widget filters and FK labels),
    or None when the relation is not filterable.

    One part per path of the labelField (`name`, `test_plan.name`, or a list
    of such paths, Issue #1464), in order, each with the kind of its column
    (helpers.label_field.label_parts: string, enum, integer, number, decimal,
    boolean, date, date-time or time). A missing labelField means `name`.
    Every path is checked against schema.prisma (_check_label_path): a
    missing segment, a to-many hop, a relation as the last segment or a Json
    / Bytes column fails generation, since `buildFilter` / `buildOrderBy`
    could not turn the path into a valid Prisma clause. A one-column path to
    a column the Prisma model lacks (a virtual label), or a path the JSON
    schema cannot resolve (validate.py 2c reports it; the label renderers fall
    back), makes the relation not filterable, with a warning.
    """
    where = f"'{model_name}.{prop_name}' (x-relationship.labelField {label_field!r})"
    paths = _label_field_path_list(label_field) or ['name']
    if not all([_check_label_path(where, target, path) for path in paths]):
        return None
    try:
        resolve_label_paths(paths, target, schema)
    except ValueError as exc:
        # A path the JSON schema cannot resolve: validate.py (2c) reports it in a real run, and the label
        # renderers fall back. The relation is left unfilterable, as before Issue #1464.
        warnings.warn(f"{where}: {exc} The relation is not filterable or sortable by its label.")
        return None
    try:
        return label_parts(paths, target, schema)
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from exc


def _label_field_path_list(label_field) -> list:
    if isinstance(label_field, str):
        return [label_field] if label_field else []
    if isinstance(label_field, list):
        return [str(p) for p in label_field if p]
    return []


def relation_filter_ts(parts: list) -> str:
    """The `RelationFilterMap` entry (lib/_pagination.ts) of a relation's
    label parts as TS source: `{ field: 'name' }` for a label of one text
    column (matched by one `contains`, as before Issue #1464),
    `{ parts: [...] }` otherwise."""
    entry = relation_filter_entry(parts)
    if 'field' in entry:
        return f"{{ field: '{entry['field']}' }}"
    return f"{{ parts: {json.dumps(entry['parts'], ensure_ascii=False)} }}"


def relation_filter_entry(parts: list) -> dict:
    """The `RelationFilter` value (lib/_pagination.ts) of a relation's label
    parts, as a dict for JSON: see relation_filter_ts()."""
    if len(parts) == 1 and parts[0]['kind'] == 'string':
        return {'field': parts[0]['path']}
    return {'parts': parts}


def _has_user_relation(model_name: str, relation: str) -> bool:
    """True when `model_name`'s Prisma model has a to-one relation field
    `relation` (`creator` / `updater`) to `user`, and `user` has a `name`
    column to label it by. False without registered Prisma models."""
    pm = _prisma_models.get(model_name)
    user = _prisma_models.get('user')
    if pm is None or user is None or 'name' not in user.fields:
        return False
    field = pm.fields.get(relation)
    return bool(field and field.is_relation_object and not field.is_list and field.prisma_type == 'user')


def _column_filter_kind(prop: dict) -> str:
    """Prisma clause-shape kind for buildFilter/buildOrderBy's runtime dispatch
    (app-generator#753): a plain 'contains' filter crashes against a native
    enum/DateTime/Decimal column, so the runtime needs to know which clause
    shape each column requires.
    """
    if prop.get('_prisma_native_enum_type'):
        return 'enum'
    if prop.get('_prisma_decimal_type'):
        return 'decimal'
    if prop.get('format') in ('date-time', 'date', 'time'):
        # 'time' (Prisma DateTime @db.Timetz) reuses the 'date' clause shape
        # unchanged (app-generator#756/cmd_1195): empirically verified via
        # $queryRaw against a real @db.Timetz column (subtask_1195b) that
        # Postgres casts ANY timestamp-shaped comparison value to `timetz`
        # before comparing, silently discarding its date part -- a filter
        # value built from a full-date-and-time MUI picker (whatever date
        # happens to be selected) still compares correctly against the
        # stored time-of-day. No separate clause shape or date-part
        # normalization is needed.
        return 'date'
    actual = _get_actual_type(prop)
    if actual == 'boolean':
        return 'boolean'
    if actual in ('integer', 'number'):
        return 'number'
    return 'string'


# Fixed iteration/report order for the filter/sort wiring-check spec
# (app-generator cmd_1200(b)) -- every ColumnFilterKind lib/_pagination.ts
# dispatches on, kept in sync with lib/_pagination.ts's ColumnFilterKind type.
FILTER_SORT_KIND_ORDER = ['string', 'enum', 'boolean', 'number', 'decimal', 'date']

# Cross-cutting audit/base columns are excluded from representative selection
# even where a schema happens to declare one of these names explicitly --
# they're injected separately per-entity (id/created_at/updated_at/
# creator_id/assignee_id, see build_context's own _scalar_props) and aren't
# representative of "a real schema-declared column of this kind".
_FILTER_SORT_EXCLUDED_PROPS = frozenset(
    {'id', 'created_at', 'updated_at', 'creator_id', 'updater_id', 'assignee_id'}
)


def select_filter_sort_representatives(entities: list, schema: dict) -> dict:
    """For each ColumnFilterKind (lib/_pagination.ts) present among this
    schema's (api: true, test: true, list: true) entities' own declared
    scalar columns, auto-select one representative (entity, column) --
    the first one encountered in schema/entity iteration order.

    Backs a single generated cy:api spec (cmd_1200(b)) that exercises
    FIELD_KINDS -> buildFilter/buildOrderBy's real dispatch path against
    each consumer repo's own actual entities, via plain REST GET queries
    (no MUI filter operator -- see lib/_pagination.ts's FilterEntry doc
    comment: a REST caller via parsePageOpts only ever produces a bare
    scalar, so this can only reach each kind's *default* clause -- the
    full operator matrix is lib/_pagination.test.ts's job, not this
    spec's). No new x-* key: representative selection is a pure read of
    already-computed `_column_filter_kind` classification.

    A kind absent from the schema entirely is reported (not silently
    dropped) via the returned `uncovered` list, so a caller can surface
    "this repo has no X-kind column" explicitly rather than looking like
    full coverage when it isn't.
    """
    selected: dict[str, dict] = {}
    for entity in entities:
        gen_cfg = entity.get('generate_config') or {}
        if not gen_cfg.get('test'):
            continue
        if not gen_cfg.get('api'):
            continue
        if gen_cfg.get('list', True) is False:
            continue
        parent = entity['parent']
        model = entity.get('model') or parent
        model_def = _raw_def(model, schema)
        if not model_def:
            continue
        filtered_props = filter_fields(model_def.get('properties') or {}, gen_cfg.get('fields'))
        write_only = set(get_write_only_field_names(model_def.get('properties') or {}))
        for prop, defn in filtered_props.items():
            if prop in _FILTER_SORT_EXCLUDED_PROPS or prop in write_only:
                continue
            if not _is_scalar_prop(defn):
                continue
            kind = _column_filter_kind(defn)
            if kind in selected:
                continue
            # Issue #901: a column the list may not search would only show its
            # filter being dropped; pick one the allow-list accepts.
            if not _searchable_columns(model, [prop], filtered_props):
                continue
            selected[kind] = {
                'entity': parent,
                'pascal': to_pascal_case(parent),
                'api_path': f'/api/{parent}',
                'column': prop,
            }
        if len(selected) == len(FILTER_SORT_KIND_ORDER):
            break
    uncovered = [k for k in FILTER_SORT_KIND_ORDER if k not in selected]
    return {'selected': selected, 'uncovered': uncovered, 'kind_order': FILTER_SORT_KIND_ORDER}


def _dedupe_ordered(items):
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


# ---------------------------------------------------------------------------
# Form data extraction  (actions.ts / api routes)
# ---------------------------------------------------------------------------

def _build_form_data_gets(prop_infos: list[dict], required_props: set | None = None) -> str:
    required_props = required_props or set()
    lines = []
    for p in prop_infos:
        prop     = p['prop']
        var_name = p['var_name']
        defn     = p['def']
        actual   = _get_actual_type(defn)
        nullable = _is_nullable(defn)
        fmt      = defn.get('format')
        pattern  = defn.get('pattern')

        if actual == 'string' and fmt in ('date', 'date-time', 'time'):
            if nullable:
                lines.append(
                    f"  const {var_name}Str = data.get('{prop}') as string | null;\n"
                    f"  const {var_name} = {var_name}Str ? new Date({var_name}Str) : null;"
                )
            elif prop in required_props:
                # Non-nullable + required: '' (an untouched-then-cleared
                # field -- form_data_sets emits `?.toISOString() || ''`)
                # turns into `new Date('')` == Invalid Date -- but
                # isMissingValue() (service_validation.ts) already treats
                # any Date failing isNaN(.getTime()) as missing, so
                # REQUIRED_FIELDS cleanly rejects this with an AppError
                # before it ever reaches Prisma. Left as the original
                # unconditional construction: the service function's
                # parameter type is plain `Date` (get_ts_type for a
                # non-nullable date), so this must never become a
                # `Date | null` expression.
                lines.append(
                    f"  const {var_name}Str = data.get('{prop}') as string;\n"
                    f"  const {var_name} = new Date({var_name}Str);"
                )
            else:
                # Non-nullable + NOT required: schema_deriver only omits a
                # non-nullable field from `required:` when it carries a
                # Prisma @default(...) (static or dynamic now()) --
                # _default_value's has_db_default reasoning. Unlike the
                # required case above, there is no REQUIRED_FIELDS check to
                # rely on, so an Invalid Date here would reach Prisma raw
                # and crash it (the required-*child*-row equivalent of this
                # bug reaches this same failure a different way -- see
                # `service.ts.jinja2`'s catch-all below; this parent-field
                # branch was latent but unconfirmed by any failing spec --
                # fixed here defensively, mirroring the Decimal case above).
                # Falls back to the schema default (or "now") so the
                # column stays legally NOT NULL, keeping the const's type
                # plain `Date` throughout, matching the non-nullable
                # parameter type.
                date_fallback = f"new Date('{defn['default']}')" if 'default' in defn else 'new Date()'
                lines.append(
                    f"  const {var_name}Str = data.get('{prop}') as string;\n"
                    f"  const {var_name}Raw = {var_name}Str ? new Date({var_name}Str) : null;\n"
                    f"  const {var_name} = {var_name}Raw && !isNaN({var_name}Raw.getTime()) ? {var_name}Raw : {date_fallback};"
                )
        elif actual == 'boolean':
            lines.append(f"  const {var_name} = data.get('{prop}') === 'true';")
        elif actual in ('integer', 'number'):
            # An empty numeric input reaches here as either a missing key
            # (data.get() -> null: a cleared nullable integer-enum, which the
            # client omits, cmd_472/R-2) or '' (a plain number input:
            # form_data_sets sends `{p}Ref.current?.value || ''`). Number()
            # turns both into 0, so a cleared field was silently saved as 0
            # -- or rejected by a `minimum` rule above 0 -- instead of being
            # treated as empty. Treat null and '' alike as "no value".
            raw = f"{var_name}Raw"
            empty = f"{raw} === null || {raw} === ''"
            if nullable:
                # Nullable column: empty is saved as null.
                fallback = 'null'
            elif defn.get('default') is not None:
                # Non-nullable with a schema default: empty falls back to it,
                # so the column stays legally NOT NULL.
                default_val = defn['default']
                fallback = str(int(default_val)) if actual == 'integer' else str(default_val)
            elif prop in required_props:
                # Non-nullable + required, no default: NaN keeps the const's
                # type plain `number` (the service parameter type) and
                # isMissingValue() (service_validation.ts) treats NaN as
                # missing, so REQUIRED_FIELDS rejects it with an AppError.
                fallback = 'NaN'
            else:
                # Non-nullable, not required, no static default: the column
                # has a dynamic Prisma @default (e.g. autoincrement()), so no
                # REQUIRED_FIELDS check runs and NaN would reach Prisma raw.
                # Keeps the previous value (0).
                fallback = '0'
            lines.append(
                f"  const {raw} = data.get('{prop}') as string | null;\n"
                f"  const {var_name} = {empty} ? {fallback} : Number({raw});"
            )
        elif actual == 'string' and (pattern == '^c[a-z0-9]{24,}$' or defn.get('x-relationship')) and nullable:
            lines.append(f"  const {var_name} = (data.get('{prop}') as string | null) || null;")
        elif actual == 'string' and defn.get('_prisma_native_enum_type') and defn.get('enum'):
            # Prisma nativeEnum-backed field: cast the raw FormData string to
            # the literal union get_ts_type() derives, matching the
            # narrower type the service layer now expects (cmd_446 pilot).
            suffix = ' | null' if nullable else ''
            lines.append(f"  const {var_name} = data.get('{prop}') as {get_ts_type(defn)}{suffix};")
        elif actual == 'string' and defn.get('_prisma_decimal_type'):
            # Decimal fields are exposed as JSON type "string", but
            # an untouched/cleared field submits '' via FormData -- passed
            # straight through, that reaches Prisma as the literal string ''
            # and fails with "Failed to parse empty string. Expected decimal
            # String." This is a product-code defect, not a test defect --
            # clearing an optional numeric field is a normal user action.
            if nullable:
                # A nullable Decimal column legally accepts null for "cleared".
                lines.append(f"  const {var_name} = (data.get('{prop}') as string | null) || null;")
            elif prop in required_props:
                # Non-nullable + required: '' already fails REQUIRED_FIELDS/
                # isMissingValue (service_validation.ts) cleanly -- no
                # fallback needed, and none is safe here: the service
                # function's parameter type is plain `string`
                # (get_ts_type for a non-nullable Decimal), so this must
                # never become a `string | null` expression (a regression
                # caught by test:decimal-gate's required-column branch:
                # TS2345 assigning `string | null` to `string`).
                lines.append(f"  const {var_name} = data.get('{prop}') as string;")
            else:
                # Non-nullable + NOT required: schema_deriver only omits a
                # non-nullable field from `required:` when it carries a
                # Prisma @default(...) (_default_value's has_db_default
                # reasoning) -- client-clearable, with no REQUIRED_FIELDS
                # check to catch it, so '' must fall back to a legal
                # Decimal string here instead of reaching Prisma raw. Uses
                # the schema default when declared, else '0' (always a
                # valid Decimal literal) -- never `null`, for the same
                # non-nullable-parameter-type reason as the required branch.
                default_val = defn.get('default')
                fallback = f"'{default_val}'" if default_val is not None else "'0'"
                lines.append(f"  const {var_name} = (data.get('{prop}') as string) || {fallback};")
        else:
            suffix = ' | null' if nullable else ''
            lines.append(f"  const {var_name} = data.get('{prop}') as string{suffix};")
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Child data analysis
# ---------------------------------------------------------------------------

def _get_child_parent_id_props(child_name: str, model: str, parent_rels_raw: list[dict],
                               schema: dict, child_entry: dict | None = None) -> set[str]:
    """What FK props in the child definition point back to the parent?

    For self-referential children, uses the recorded `parent_fk` (`x-parent-fk`)
    when the entry carries one (DataGrid children, as in `resolve_parent_fk_props`),
    else the parent's own many-to-one rels to itself.
    Otherwise scans the child's x-relationship annotations via get_parent_fk_props,
    falling back to the '{model}_id' convention if no annotated FK is found.
    """
    if child_name == model:
        declared = (child_entry or {}).get('parent_fk')
        if declared and child_entry.get('output_type') not in ('list', 'comments'):
            return set(declared)
        return {r['prop_name'] for r in parent_rels_raw if r['target'] == model}
    child_def = _raw_def(child_name, schema)
    if child_entry is not None:
        return resolve_parent_fk_props(child_entry, child_def, model)
    return get_parent_fk_props(child_def, model)


def _child_readonly_field_names(child_name: str, child_props_dict: dict, schema: dict, model: str) -> set[str]:
    """Resolve x-readonly-fields (entity-level) + x-readonly (per-field) for a
    DataGrid child entity — the child-grid counterpart of build_context()'s own
    `_ro_from_entity`/`_ro_from_props` (cmd_874 subtask_874i). x-readonly-fields
    is read from the child's own definitions entry directly (not via _raw_def),
    mirroring the parent's view-scoped read (see _raw_def's docstring note) —
    child grid entities referenced by `children:` have no raw/view split today,
    so `schema['definitions'][child_name]` already is the view-equivalent entry.
    Fails closed (cmd_642 precedent) on an x-readonly-fields entry that names an
    unknown property, rather than silently leaving it editable.
    """
    _child_entry = schema['definitions'].get(child_name, {}) or {}
    _ro_from_entity: set[str] = set(_child_entry.get('x-readonly-fields') or [])
    _unresolved = sorted(_ro_from_entity - set(child_props_dict))
    if _unresolved:
        raise ValueError(
            f"x-readonly-fields on child entity '{child_name}' (under '{model}') references "
            f"unknown propert{'y' if len(_unresolved) == 1 else 'ies'}: {_unresolved}. "
            "Each entry must be an exact property name."
        )
    _ro_from_props: set[str] = {
        fn for fn, fp in child_props_dict.items()
        if isinstance(fp, dict) and fp.get('x-readonly')
    }
    return _ro_from_entity | _ro_from_props


def _child_readonly_default_value(prop_name: str, defn: dict, child_def: dict) -> str:
    """Server-side create-time default literal for a readonly child-grid
    column. A row is still `create`d with all its columns even when one of
    them is readonly (the row itself is new — there is no prior value to
    keep), so the client-submitted value is replaced with a schema-derived
    default instead of being dropped outright (contrast
    _build_child_nested_update's `update` branch, which omits the key
    entirely — see field_map_update below).

    A third near-duplicate of this same schema-default-literal logic
    (generators.py's `_new_prop_val` seeds the client-side new-row grid
    state; build_context.py's own `_default_value` seeds the parent's
    page_new defaults) — kept separate rather than shared because neither
    runs in this function's scope: `_new_prop_val` emits for the browser,
    and `_default_value` is a closure over build_context()'s parent-model
    locals (model_def, is required, etc.) not available here for a child.
    """
    actual = _get_actual_type(defn)
    fmt = defn.get('format')
    is_req = prop_name in (child_def.get('required') or [])
    is_null = _is_nullable(defn)
    has_db_default = 'default' in defn or (not is_req and not is_null)
    if actual == 'string' and fmt in ('date', 'date-time', 'time'):
        return 'new Date()' if has_db_default else 'null'
    if actual in ('integer', 'number'):
        if has_db_default and defn.get('default') is not None:
            schema_default = defn['default']
            return str(int(schema_default)) if actual == 'integer' else str(schema_default)
        return 'null'
    if actual == 'string':
        if defn.get('_prisma_native_enum_type') and 'default' in defn:
            return f"'{defn['default']}'"
        if defn.get('_prisma_native_enum_type') and isinstance(defn.get('enum'), list) and defn['enum']:
            return f"'{defn['enum'][0]}'"
        if isinstance(defn.get('enum'), list) and defn['enum']:
            if 'default' in defn:
                return f"'{defn['default']}'"
            return f"'{defn['enum'][0]}'"
        if 'default' in defn:
            return f"'{defn['default']}'"
        return "''"
    if actual == 'boolean':
        return str(defn.get('default', False)).lower()
    return 'null'


def _list_child_attach_fk(child_raw: dict, schema: dict, parent_model: str) -> str | None:
    """FK column that attaches a list child to `parent_model`, or None.

    Only a one-to-many `list` child whose structural FK to the parent is
    nullable is attached by pointing that FK at the parent (many-to-many
    children are attached through a join table and may belong to several
    parents; a required FK means the child is never attached or detached from
    the parent's list). Such a child belongs to at most one parent, so a child
    that already has another parent must not be attached to a second one.
    """
    if child_raw.get('output_type') != 'list':
        return None
    if (child_raw.get('relationship') or {}).get('type') == 'many-to-many':
        return None
    child_def = _raw_def(child_raw['name'], schema)
    if not is_optional_fk_to_parent(child_def, parent_model):
        return None
    props = child_def.get('properties', {})
    for fk in sorted(get_parent_fk_props(child_def, parent_model)):
        if fk in props:
            return fk
    return None


def _list_child_attach_callers(schema: dict, child_model: str) -> dict[str, str]:
    """{parent entity: FK column} for every entity that embeds `child_model`
    as a one-to-many list child attached through a nullable FK."""
    callers: dict[str, str] = {}
    for def_key, defn in (schema.get('definitions') or {}).items():
        if def_key.startswith('__') or def_key.endswith('_input'):
            continue
        for child in _extract_children_of(defn, schema):
            if child['name'] != child_model:
                continue
            fk = _list_child_attach_fk(child, schema, def_key)
            if fk:
                callers[def_key] = fk
    return callers


def _extract_children_of(defn: dict, schema: dict) -> list[dict]:
    from generate_types import _extract_children
    return _extract_children(defn, schema)


def _ancestor_walk_code(client: str, model: str, fk: str, start_expr: str, var: str, indent: str) -> str:
    """TypeScript that collects the ancestors of `start_expr` (the chain of
    `fk` values) into the Set `var`. A cycle already stored in the data ends
    the walk instead of looping."""
    return (
        f"{indent}const {var} = new Set<string>();\n"
        f"{indent}for (let _cursor: string | null = {start_expr}; _cursor; ) {{\n"
        f"{indent}  const _row: Record<string, string | null> | null = await {client}.{model}.findUnique({{ where: {{ id: _cursor }}, select: {{ {fk}: true }} }});\n"
        f"{indent}  _cursor = _row?.{fk} ?? null;\n"
        f"{indent}  if (!_cursor || {var}.has(_cursor)) break;\n"
        f"{indent}  {var}.add(_cursor);\n"
        f"{indent}}}\n"
    )


def _build_child_attach_guard(children_data: list[dict], model: str, for_update: bool) -> str:
    """Service-layer check that every record sent for a one-to-many list child
    can be attached to this parent: it must not already belong to another
    parent (it is never moved), and for a self-referencing child it must be
    neither the record itself nor one of its ancestors (no cycles). Both the
    Server Action and the REST route reach the service through here."""
    blocks = []
    for c in children_data:
        fk = c.get('attach_fk')
        if not fk or not c['use_connect']:
            continue
        pn, cv, cm = c['property_name'], c['child_var'], c['name']
        ids = f"{cv}Ids"
        taken = f"_{cv}Taken"
        reject = (f"throw new AppError('VALIDATION', 'A record that belongs to another parent '"
                  f" + 'or to itself cannot be attached', '{pn}', 'invalid');")
        if for_update:
            where = f"{{ id: {{ in: {ids} }}, AND: [{{ {fk}: {{ not: null }} }}, {{ {fk}: {{ not: id }} }}] }}"
        else:
            where = f"{{ id: {{ in: {ids} }}, {fk}: {{ not: null }} }}"
        lines = [
            f"    if ({ids}.length > 0) {{\n"
            f"      const {taken} = await tx.{cm}.findMany({{ where: {where}, select: {{ id: true }} }});\n"
            f"      if ({taken}.length > 0) {reject}\n"
        ]
        if for_update and cm == model:
            lines.append(f"      if ({ids}.includes(id)) {reject}\n")
            lines.append(_ancestor_walk_code('tx', cm, fk, 'id', f"_{cv}Ancestors", '      '))
            lines.append(f"      if ({ids}.some((kid) => _{cv}Ancestors.has(kid))) {reject}\n")
        lines.append("    }")
        blocks.append(''.join(lines))
    return '\n'.join(blocks)


def _exclusive_parent_columns(child_name: str, schema: dict) -> dict[str, list[str]]:
    """Structural parent FK columns per parent listed in the child's
    `x-exclusive-parents` (parent entity -> sorted columns).

    Empty when the child does not declare the key, so schemas without it are
    unaffected. Each parent's columns are resolved with the same lookup the
    child's own parent link uses (`resolve_parent_fk_props`), so an unrelated FK
    to the same entity is kept out.
    """
    child_def = _raw_def(child_name, schema)
    declared = child_def.get('x-exclusive-parents')
    if not isinstance(declared, list):
        return {}
    defs = schema.get('definitions') or {}
    columns: dict[str, list[str]] = {}
    for parent in declared:
        cols: set[str] = set()
        for entry in _extract_children_of(defs.get(parent) or {}, schema):
            if entry['name'] != child_name or entry.get('output_type') in ('list', 'comments'):
                continue
            cols |= resolve_parent_fk_props(entry, child_def, parent)
        columns[parent] = sorted(cols)
    return columns


def _exclusive_parent_all_columns(child_name: str, schema: dict) -> list[str]:
    """Every listed parent's structural FK column, sorted and de-duplicated.

    This is the full set the exactly-one-owner check counts; it is not the
    per-parent subset used to hide columns on one parent's screen.
    """
    return sorted({c for cols in _exclusive_parent_columns(child_name, schema).values() for c in cols})


def _exclusive_parent_fks(child_raw: dict, model: str, schema: dict) -> list[str]:
    """Structural parent FK columns of the OTHER parents listed in the child's
    `x-exclusive-parents`, as seen from the screen of parent `model`.

    Empty when the child does not declare the key or `model` is not listed, so
    schemas without the key are unaffected.
    """
    columns = _exclusive_parent_columns(child_raw['name'], schema)
    if model not in columns:
        return []
    return sorted({c for parent, cols in columns.items() if parent != model for c in cols})


def _build_child_data(children_raw: list[dict], model: str, schema: dict,
                      parent_rels_raw: list[dict]) -> list[dict]:
    result = []
    for child_raw in children_raw:
        child_name   = child_raw['name']
        prop_name    = child_raw['property_name']
        output_type  = child_raw.get('output_type')
        relationship = child_raw.get('relationship') or {}

        is_many_to_many = relationship.get('type') == 'many-to-many'

        child_def  = _raw_def(child_name, schema)

        # Optional FK list: non-m2m list child whose FK to parent is nullable.
        # Treat like m2m (connect/set) — add/remove existing entities, no inline create.
        is_optional_fk_list = (
            output_type == 'list' and not is_many_to_many
            and is_optional_fk_to_parent(child_def, model)
        )
        use_connect = is_many_to_many or child_name == model or is_optional_fk_list
        # Independent child: can create, edit, or delete its own rows
        # through its own generated page(s)/route(s) -- the parent form
        # shows it read-only, since only the child's own CRUD can write it.
        #
        # Corrected (cmd_1098): whether the parent may still add/edit/delete
        # this child inline is decided by whether the CHILD can write itself
        # (new/edit/delete), not by whether it merely has an x-generate block
        # at all. A child whose x-generate declares list/view only (new,
        # edit, delete all False -- e.g. receiving_receipt_line) has no write
        # path of its own and must stay addable/editable from the parent;
        # the earlier `bool(x-generate)` formula wrongly treated it as
        # independent (read-only on the parent) merely because it has its
        # own list/view page. See helpers.schema_helpers.
        # child_has_own_write_capability's docstring for the exact rule and
        # defaults.
        #
        # Not gated on output_type == 'list': before issue #520/PR#528, an
        # independent (own x-generate) child could only ever be output_type
        # 'list' (generate_types.py's extract_entities() rejected any other
        # combination), so gating this on output_type == 'list' was an
        # equivalent, harmless simplification. PR#528 lifted that
        # restriction to allow a non-'list' output_type (grid-style embed)
        # for an independent child too, but this gate was never updated to
        # match -- every independent, non-'list' child (e.g. goods_receipt_line,
        # x-approval + self-referencing FK, once x-outputType: list is
        # removed) silently fell through to is_independent=False, which
        # embedded_ch's own child_nested_create/child_nested_update
        # generation (below) then treated as writable via the parent's own
        # service, producing a TS2322 (cmd_1047 ruling, subtask_1047g).
        is_independent = (
            not is_many_to_many
            and child_has_own_write_capability(schema['definitions'].get(child_name, {}).get('x-generate'))
        )
        child_props_dict = child_def.get('properties', {})

        parent_id_props = _get_child_parent_id_props(child_name, model, parent_rels_raw, schema, child_raw)

        # System-managed bridge FKs: never client-writable via the parent's nested
        # create/update body (they're set internally by reservation/approval flows,
        # e.g. purchase_per_item.approvable_id / inventory_transactionable_id).
        # one-to-one_bridge relations (e.g. approvable_id) are always excluded;
        # a strategy: ledger_transaction reservation's own lineTransactionableField
        # (e.g. inventory_transactionable_id) has no x-relationship, so it is
        # excluded by name instead.
        _child_bridge_excludes = {
            k for k, v in child_props_dict.items()
            if isinstance(v, dict) and (v.get('x-relationship') or {}).get('type') == 'one-to-one_bridge'
        }
        _parent_xres = _raw_def(model, schema).get('x-reservation') or {}
        if (
            (_parent_xres.get('transaction') or {}).get('strategy') == 'ledger_transaction'
            and _parent_xres.get('lines') == prop_name
        ):
            _line_txable_f = (_parent_xres.get('result') or {}).get('lineTransactionableField')
            if _line_txable_f:
                _child_bridge_excludes.add(_line_txable_f)

        # Fields WITHOUT id (for create body)
        props_no_id = [
            k for k in child_props_dict
            if k not in parent_id_props and k not in _EXCLUDE_ID_TS and k != 'id'
            and k not in _child_bridge_excludes
        ]
        # Fields WITH id — same set as props_no_id but with `id` prepended.
        # Kept as a separate var so call sites that don't need the id (the
        # create body) don't carry it through.
        props_with_id = ['id', *props_no_id]

        field_type = (
            '{ ' +
            '; '.join(f'{p}: {get_ts_type(child_props_dict[p])}' for p in props_no_id) +
            ' }'
        ) if props_no_id else '{}'

        # `id?: string` so the form can distinguish kept items (have id, route
        # to update) from new ones (no id, route to create) at diff time.
        field_type_with_id = (
            '{ id?: string; ' +
            '; '.join(f'{p}: {get_ts_type(child_props_dict[p])}' for p in props_no_id) +
            ' }'
        ) if props_no_id else '{ id?: string }'

        def _is_nullable_cuid(defn: dict) -> bool:
            t = defn.get('type')
            return (isinstance(t, list) and 'null' in t
                    and defn.get('pattern') == '^c[a-z0-9]{24,}$')

        # x-readonly-fields / x-readonly on the child entity (cmd_874
        # subtask_874i): the UI's editable flag (generators.py
        # column_def_context, via readonly_field_names below) and this
        # write path both need to honor it. Asymmetric by design (874g
        # report): a create still needs *some* value for a readonly column
        # (the row is new — there is no prior value to preserve), so
        # field_map_create substitutes a schema-derived default; an update
        # instead omits the key entirely from `data:` so Prisma leaves the
        # existing value untouched. field_map_update is used only for the
        # `update:` (existing-row) branch in _build_child_nested_update —
        # the `create:` branch there (new rows added during an update) is a
        # create, so it keeps using field_map_create like
        # _build_child_nested_create does.
        readonly_field_names = _child_readonly_field_names(child_name, child_props_dict, schema, model)

        field_map_create = '\n'.join(
            f'          {p}: {_child_readonly_default_value(p, child_props_dict.get(p, {}), child_def)},'
            if p in readonly_field_names
            else (
                f'          {p}: f.{p} || null,'
                if _is_nullable_cuid(child_props_dict.get(p, {}))
                else f'          {p}: f.{p},'
            )
            for p in props_no_id
        )
        # x-exclusive-parents: the other listed parents' FK columns are hidden on
        # this parent's screen, so a nested update never writes them. Omitting
        # them (rather than writing `|| null`) keeps a row that already holds
        # another owner intact, where the nested check then rejects it.
        _exclusive_fks = _exclusive_parent_fks(child_raw, model, schema)
        field_map_update = '\n'.join(
            f'          {p}: f.{p} || null,'
            if _is_nullable_cuid(child_props_dict.get(p, {}))
            else f'          {p}: f.{p},'
            for p in props_no_id
            if p not in readonly_field_names and p not in _exclusive_fks
        )

        # Foreign keys of the child's own rows that point at an
        # organization-scoped entity: written straight from the client's row,
        # so service.ts checks them like the parent's own foreign keys
        # (lib/_fk_reference.ts). Only columns the nested write really takes
        # from the client are listed.
        child_fk_write_checks = []
        if not use_connect:
            _written_cols = set(props_no_id) - set(readonly_field_names)
            for _r in get_parent_relationships(child_def, schema):
                _t = _r['target']
                if _r['prop_name'] not in _written_cols or _t in ('organization', 'user'):
                    continue
                _check = _fk_reference_check(schema, _t)
                if _check is None:
                    continue
                child_fk_write_checks.append({'prop': _r['prop_name'], 'target': _t, 'self_only': _check['self_only']})

        child_var    = safe_var_name(prop_name)
        child_pascal = to_pascal_case(prop_name)
        form_key     = singularize(prop_name)

        # x-approval-lines (explicit) or x-reservation ledger_transaction lines
        # (same gap, same fix — see helpers.schema_helpers.get_approval_lines_props):
        # this child's approvable_id is pre-created (see
        # generators.py:_build_approval_lines_pre_create_code) and passed into
        # the nested create/update by index rather than from form data.
        # approvable_id itself stays in _child_bridge_excludes above (still
        # not client-writable) — _build_child_nested_create/_update append it
        # explicitly using approval_array_var.
        _parent_approval_lines = set(get_approval_lines_props(_raw_def(model, schema), model, schema))
        approval_indexed = prop_name in _parent_approval_lines
        approval_array_var = f'_{child_var}ApprIds' if approval_indexed else ''

        # Issue #604: an approval-lines / ledger_transaction-reservation-lines
        # child (get_approval_lines_props) is, by the contract documented on
        # _build_ledger_reservation_allocation_code and
        # _build_approval_lines_pre_create_code, ALWAYS nested-created with the
        # parent -- that pre-create/nested-create pairing is its only creation
        # path. Such a child commonly also declares its own x-generate (list:
        # true, view: true) so each line gets its own approve/reject page, but
        # with new/edit/api left false (it has no write path of its own).
        #
        # Issue #609 (PR#606 regression, corrected here): #604's original fix
        # forced is_independent itself to False for an approval-indexed
        # child. But is_independent is not single-purpose -- generators.py's
        # form-rendering code (indep_list_ch/readonly_indep_grid_ch) also
        # keys off it to decide whether the PARENT's edit form renders this
        # child as an interactive, writable field group (own "Add"/remove
        # controls) versus a read-only view grid, per issue #520/PR#528/
        # PR#530's ruling that an approval-lines child with its own list/view
        # page stays read-only on the parent's page (only its own dedicated
        # CRUD route may write it). Forcing is_independent to False silently
        # un-hid that "Add" control for receiving_receipt.lines.
        #
        # nested_writable is the separate axis #604 actually needed: whether
        # the parent's own generated service function must still perform a
        # nested create/update for this child, regardless of whether it also
        # has its own list/view page. embedded_ch/write_ch (below) key off
        # THIS flag for write-path plumbing; is_independent itself is left
        # untouched, so the form-rendering decision stays keyed off "does
        # this child have its own dedicated CRUD page" alone, independent of
        # whether the parent's service layer also needs to nested-create it.
        nested_writable = (not is_independent) or approval_indexed

        # cmd_413: child rows carrying their own assignee_id (e.g.
        # receiving_receipt_line under receiving_receipt) never got a
        # Trigger #1 notify — the parent-level has_assignee_id gate only
        # ever inspected the PARENT's own properties. See
        # _build_child_assignee_notify_create_code/_update_code below.
        child_has_assignee_id = 'assignee_id' in child_props_dict

        # subtask_892d GAP1: does this child's own Prisma model declare
        # creator_id/updater_id? Never derivable from child_props_dict (see
        # _model_has_audit_fields docstring) -- checked directly against the
        # parsed Prisma schema instead.
        child_has_audit_fields = _model_has_audit_fields(child_name)

        _attach_fk = _list_child_attach_fk(child_raw, schema, model) if use_connect else None
        result.append({
            **child_raw,
            **({'exclusive_parent_fks': _exclusive_fks} if _exclusive_fks else {}),
            **({
                'exclusive_columns': _exclusive_parent_all_columns(child_name, schema),
                'exclusive_owner_columns': sorted(resolve_parent_fk_props(child_raw, child_def, model)),
            } if _exclusive_fks else {}),
            'child_var':        child_var,
            'child_pascal':     child_pascal,
            'form_key':         form_key,
            'is_many_to_many':  is_many_to_many,
            'use_connect':      use_connect,
            **({'attach_fk': _attach_fk} if _attach_fk else {}),
            'is_independent':   is_independent,
            'nested_writable':  nested_writable,
            'output_type':      output_type,
            'props_no_id':      props_no_id,
            'props_with_id':    props_with_id,
            'child_prop_defs':  {p: child_props_dict[p] for p in props_no_id},
            'field_type':       field_type,
            'field_type_with_id': field_type_with_id,
            'field_map_create': field_map_create,
            'field_map_update': field_map_update,
            **({'fk_write_checks': child_fk_write_checks} if child_fk_write_checks else {}),
            'readonly_field_names': readonly_field_names,
            'approval_indexed':   approval_indexed,
            'approval_array_var': approval_array_var,
            'has_assignee_id':    child_has_assignee_id,
            'has_audit_fields':   child_has_audit_fields,
        })
    return result


def _build_child_form_data_extractions(children_data: list[dict]) -> str:
    lines = []
    for c in children_data:
        child_var = c['child_var']
        form_key  = c['form_key']
        if c['use_connect']:
            item_var  = singularize(child_var)
            item_id   = f'{item_var}Id'
            lines.append(
                f"  const {child_var}Raw = data.getAll('{form_key}[]') as string[];\n"
                f"  const {child_var}Items = {child_var}Raw.map(f => JSON.parse(f) as {{ id?: string; name?: string }});\n"
                f"  const {child_var}Ids = {child_var}Items\n"
                f"    .map(({item_var}) => {item_var}.id)\n"
                f"    .filter(({item_id}): {item_id} is string => Boolean({item_id}));"
            )
        else:
            # Items carry an optional `id` so the service can diff incoming
            # vs existing rows in the nested update — see #6 in
            # performance-plan-session.md.
            lines.append(
                f"  const {child_var}Raw = data.getAll('{form_key}[]') as string[];\n"
                f"  const {child_var}Items = {child_var}Raw.map(f => JSON.parse(f) as {c['field_type_with_id']});"
            )
    return '\n'.join(lines)


def _child_audit_create_lines(c: dict) -> str:
    """`creator_id`/`updater_id` lines for a child-row `create:` object, when
    the child's own Prisma model carries them (subtask_892d GAP1) — mirrors
    the parent row's own unconditional `creator_id: actorId, updater_id:
    actorId,` in service.ts.jinja2's add{{ parent_pascal }}/
    update{{ parent_pascal }}, both of which pass `actorId` as their first
    parameter (the name is hardcoded here, not templated, because it is a
    TypeScript-source-level constant, not a Python value)."""
    if not c.get('has_audit_fields'):
        return ''
    return "          creator_id: actorId,\n          updater_id: actorId,\n"


def _child_select(c: dict, inner: str) -> tuple[str, str]:
    """Prisma select fragment reading child `c` off its parent row, and the
    optional-chained access path to the child rows in the result.

    An x-bridge child (`bridge_via`) is not a relation of the parent model: it
    is read through the parent's `<bridge>` row (helpers/bridge_direction.py)."""
    pn = c['property_name']
    bv = c.get('bridge_via')
    if bv:
        return f"{bv['relation']}: {{ select: {{ {pn}: {inner} }} }}", f"?.{bv['relation']}?.{pn}"
    return f"{pn}: {inner}", f"?.{pn}"


def _build_bridge_child_pre_create(children_data: list[dict], oto_rels: list[dict]) -> dict[str, str]:
    """`data` body of the bridge row a parent create makes, per bridge relation
    name, for every x-bridge child: the bridge row is created with its children
    nested (`tx.<bridge>.create({ data: { <children>: { create: [...] } } })`),
    so the rows can only ever hang off the new parent's own bridge."""
    out: dict[str, str] = {}
    for c in children_data:
        bv = c.get('bridge_via')
        if not bv:
            continue
        rel = next((r for r in oto_rels if r['target'] == bv['name']), None)
        if rel is None:
            continue
        out[rel['relation_name']] = _build_child_nested_create([{**c, 'bridge_via': None}])
    return out


def _build_bridge_child_update(children_data: list[dict], model: str) -> str:
    """Statements that write the x-bridge children of a parent update, run in
    its transaction after the parent row is written.

    They update the parent's own bridge row (`<bridge>_id` read off the parent
    being updated), so the nested deleteMany/update/create act only on that
    bridge's children: a row of another parent can never be reached. A separate
    statement rather than a nested `<bridge>: { update }` in the parent's data,
    because Prisma does not mix a relation write with the unchecked scalar
    columns the parent update sets."""
    blocks = []
    for c in children_data:
        bv = c.get('bridge_via')
        if not bv:
            continue
        row = f"_{c['child_var']}Bridge"
        inner = _build_child_nested_update([{**c, 'bridge_via': None}])
        blocks.append(
            f"    const {row} = await tx.{model}.findUniqueOrThrow({{ where: {{ id }}, select: {{ {bv['fk']}: true }} }});\n"
            f"    await tx.{bv['name']}.update({{\n"
            f"      where: {{ id: {row}.{bv['fk']} }},\n"
            f"      data: {{\n{inner}\n      }},\n"
            f"    }});"
        )
    return '\n'.join(blocks)


def _build_child_nested_create(children_data: list[dict]) -> str:
    lines = []
    for c in children_data:
        if c.get('bridge_via'):
            # Written with the bridge row (_build_bridge_child_pre_create).
            continue
        pn  = c['property_name']
        cv  = c['child_var']
        fmc = c['field_map_create']
        audit = _child_audit_create_lines(c)
        if c['use_connect']:
            lines.append(f"      {pn}: {{\n        connect: {cv}Ids.map((id) => ({{ id }})),\n      }},")
        elif c.get('approval_indexed'):
            # x-approval-lines: approvable_id was pre-created (in index order,
            # matching this same `{cv}Items` array) — see
            # generators.py:_build_approval_lines_pre_create_code.
            arr = c['approval_array_var']
            lines.append(
                f"      {pn}: {{\n"
                f"        create: {cv}Items.map((f, _i) => ({{\n"
                f"{fmc}\n"
                f"{audit}"
                f"          approvable_id: {arr}[_i],\n"
                f"        }})),\n"
                f"      }},"
            )
        else:
            lines.append(f"      {pn}: {{\n        create: {cv}Items.map(f => ({{\n{fmc}\n{audit}        }})),\n      }},")
    return '\n'.join(lines)


def _build_child_nested_update(children_data: list[dict]) -> str:
    lines = []
    for c in children_data:
        if c.get('bridge_via'):
            # Written through the bridge row (_build_bridge_child_update).
            continue
        pn  = c['property_name']
        cv  = c['child_var']
        fmc = c['field_map_create']
        fmu = c['field_map_update']
        audit = _child_audit_create_lines(c)
        if c['use_connect']:
            lines.append(f"      {pn}: {{\n        set: {cv}Ids.map((id) => ({{ id }})),\n      }},")
        elif c.get('approval_indexed'):
            # x-approval-lines: newly-added lines (no id) get an approvable
            # pre-created in the same filter order — see
            # generators.py:_build_approval_lines_pre_create_code(mode='update').
            # Existing lines (have id) keep their original approvable_id untouched.
            arr = c['approval_array_var']
            lines.append(
                f"      {pn}: {{\n"
                f"        deleteMany: {{ id: {{ notIn: {cv}Items.map(f => f.id).filter((id): id is string => Boolean(id)) }} }},\n"
                f"        update: {cv}Items.filter(f => f.id).map(f => ({{\n"
                f"          where: {{ id: f.id! }},\n"
                f"          data: {{\n{fmu}\n          }},\n"
                f"        }})),\n"
                f"        create: {cv}Items.filter(f => !f.id).map((f, _i) => ({{\n"
                f"{fmc}\n"
                f"{audit}"
                f"          approvable_id: {arr}[_i],\n"
                f"        }})),\n"
                f"      }},"
            )
        else:
            # Diff incoming vs existing instead of nuke-and-rebuild
            # (#6 in performance-plan-session.md). Items the form returned
            # with an id are kept (and updated in place); ids no longer
            # present are deleted; items without an id are created. This
            # turns N statements per update into roughly K_new + K_changed
            # + 1 (vs the old K_existing + K_new). New rows (the `create:`
            # branch) get creator_id/updater_id like any other create
            # (subtask_892d GAP1); existing rows (the `update:` branch above)
            # deliberately do not — creator_id is immutable post-creation and
            # Prisma's update input type makes updater_id optional there, so
            # leaving it untouched on an edit is not a compile error and is
            # out of this fix's scope (only the two reported `create:` paths).
            lines.append(
                f"      {pn}: {{\n"
                f"        deleteMany: {{ id: {{ notIn: {cv}Items.map(f => f.id).filter((id): id is string => Boolean(id)) }} }},\n"
                f"        update: {cv}Items.filter(f => f.id).map(f => ({{\n"
                f"          where: {{ id: f.id! }},\n"
                f"          data: {{\n{fmu}\n          }},\n"
                f"        }})),\n"
                f"        create: {cv}Items.filter(f => !f.id).map(f => ({{\n{fmc}\n{audit}        }})),\n"
                f"      }},"
            )
    return '\n'.join(lines)


def _fk_reference_check(schema: dict, target: str) -> dict | None:
    """How a write that points a foreign key at `target` must check the row it
    names, or None when the reference is not one the client chooses.

    Organization and user targets are excluded: the organization column has its
    own membership rule, and foreign keys to user (creator, assignee) belong to
    the server-value rules. Every other target is checked for reachability by
    the actor (lib/_reachability.ts) -- the same conditions the target's own
    list and detail reads apply: organization (when the target has the column),
    x-self-only, and read permission. A target that is not a generated entity
    has no permission rows to check and is skipped.
    """
    if target in ('organization', 'user'):
        return None
    defs = schema['definitions']
    t_def = defs.get(f'__{target}', {}) or defs.get(target, {})
    view_def = defs.get(target, {}) or {}
    if t_def.get('properties', {}).get('organization_id') is None and not view_def.get('x-generate'):
        return None
    is_self_only, _bypass = get_self_only_flags(view_def)
    if not is_self_only:
        is_self_only, _bypass = get_self_only_flags(t_def)
    return {'target': target, 'self_only': is_self_only}


def _fk_load_expr(target: str) -> str:
    return (f"load: (_id: string) => prisma.{target}.findUnique({{ where: {{ id: _id }} }}) "
            f"as Promise<Record<string, unknown> | null>")


def _set_fk_checks(children_data: list[dict], schema: dict) -> list[dict]:
    """To-many sets chosen on the parent (a many-to-many set, or a one-to-many
    list attached through the child's nullable foreign key): each member is a
    reference to a row of the child entity, checked like a single foreign key
    (lib/_fk_reference.ts)."""
    checks = []
    for c in children_data:
        if not c['use_connect']:
            continue
        check = _fk_reference_check(schema, c['name'])
        if check is None:
            continue
        checks.append({
            'prop': c['property_name'],
            'ids_var': f"{c['child_var']}Ids",
            'target': c['name'],
            'self_only': check['self_only'],
            'kind': 'many_to_many' if c.get('is_many_to_many') else 'one_to_many',
        })
    return checks


def _child_fk_delete_checks(children_data: list[dict]) -> list[dict]:
    """Inline child rows written by the parent whose own foreign keys are checked:
    deleting the parent deletes them, so their stored references are checked too.

    `select` is the Prisma select entry that reads the rows off the parent row and
    `path` the access path to them (`_row` + path), both from `_child_select`: an
    x-bridge child is reached through the parent's bridge row, not as a relation of
    the parent model (Issue #1466)."""
    out = []
    for c in children_data:
        if c['use_connect'] or not c.get('fk_write_checks'):
            continue
        inner = '{ select: { ' + ''.join(f"{k['prop']}: true, " for k in c['fk_write_checks']) + '} }'
        select, path = _child_select(c, inner)
        # The bridge FK of an x-bridge parent is required (§7.6), so the path needs no `?.`.
        out.append({'prop': c['property_name'], 'checks': c['fk_write_checks'],
                    'select': select, 'path': path.replace('?.', '.')})
    return out


def _build_child_fk_check(children_data: list[dict], for_update: bool,
                          schema: dict | None = None, model: str | None = None) -> str:
    """Service-layer check for the foreign keys carried by nested child rows:
    each one that points at an organization-scoped entity must reference a row
    the actor may use, exactly like the parent's own foreign keys. On update an
    existing row's unchanged value is not checked again, and a row the update
    drops is checked like a cleared reference (its stored target must be
    reachable).

    With `schema` and `model`, the members of a to-many set chosen on the parent
    are checked the same way: an added member must be reachable (else NOT_FOUND),
    a removed member must be reachable (else PERMISSION_DENIED), and a member
    kept unchanged is not checked again."""
    blocks = []
    for c in children_data:
        checks = c.get('fk_write_checks') or []
        if c['use_connect'] or not checks:
            continue
        cv, cm = c['child_var'], c['name']
        prev = f"_{cv}FkPrev"
        dropped = f"_{cv}Dropped"
        if for_update:
            sel = ', '.join(f"{k['prop']}: true" for k in checks)
            blocks.append(
                f"  const {prev} = new Map((await prisma.{cm}.findMany({{\n"
                f"    where: {{ id: {{ in: {cv}Items.map((f) => f.id).filter((x): x is string => Boolean(x)) }} }},\n"
                f"    select: {{ id: true, {sel} }},\n"
                f"  }})).map((r) => [r.id, r] as const));\n"
            )
            if model:
                # Rows of this parent that the nested update's deleteMany removes.
                _dsel, _dpath = _child_select(
                    c,
                    f"{{ where: {{ id: {{ notIn: {cv}Items.map((f) => f.id).filter((x): x is string => Boolean(x)) }} }}, select: {{ {sel} }} }}",
                )
                blocks.append(
                    f"  const {dropped} = (await prisma.{model}.findUnique({{\n"
                    f"    where: {{ id }},\n"
                    f"    select: {{ {_dsel} }},\n"
                    f"  }})){_dpath} ?? [];\n"
                )
        entries = []
        for k in checks:
            p, t = k['prop'], k['target']
            so_expr = ", selfOnly: true" if k.get('self_only') else ''
            prev_expr = f", previousId: f.id ? {prev}.get(f.id)?.{p} : undefined" if for_update else ''
            entries.append(
                f"    ...{cv}Items.map((f) => ({{ model: '{t}'{so_expr}, id: f.{p}{prev_expr}, "
                f"{_fk_load_expr(t)} }})),"
            )
        if for_update and model:
            for k in checks:
                p, t = k['prop'], k['target']
                so_expr = ", selfOnly: true" if k.get('self_only') else ''
                entries.append(
                    f"    ...{dropped}.map((f) => ({{ model: '{t}'{so_expr}, id: null, previousId: f.{p}, "
                    f"{_fk_load_expr(t)} }})),"
                )
        blocks.append("  await assertFkReferencesUsable(actorId, [\n" + '\n'.join(entries) + "\n  ]);")
    if schema is not None:
        for s in _set_fk_checks(children_data, schema):
            pn, ids, t = s['prop'], s['ids_var'], s['target']
            so_expr = ", selfOnly: true" if s['self_only'] else ''
            if not for_update:
                blocks.append(
                    "  await assertFkReferencesUsable(actorId, [\n"
                    f"    ...{ids}.map((_m) => ({{ model: '{t}'{so_expr}, id: _m, {_fk_load_expr(t)} }})),\n"
                    "  ]);"
                )
                continue
            prev = f"_{ids}Prev"
            blocks.append(
                f"  const {prev} = ((await prisma.{model}.findUnique({{ where: {{ id }}, select: {{ {pn}: {{ select: {{ id: true }} }} }} }}))?.{pn} ?? []).map((r) => r.id);\n"
                "  await assertFkReferencesUsable(actorId, [\n"
                f"    ...{ids}.filter((_m) => !{prev}.includes(_m)).map((_m) => ({{ model: '{t}'{so_expr}, id: _m, {_fk_load_expr(t)} }})),\n"
                f"    ...{prev}.filter((_m) => !{ids}.includes(_m)).map((_m) => ({{ model: '{t}'{so_expr}, id: null, previousId: _m, {_fk_load_expr(t)} }})),\n"
                "  ]);"
            )
    return '\n'.join(blocks)


def _exclusive_check_children(children_data: list[dict]) -> list[dict]:
    """Write children whose rows are owned by exactly one of several listed
    parents (x-exclusive-parents) and are written by the parent's own nested
    create/update. A connect-style child writes no owned rows."""
    return [c for c in children_data if c.get('exclusive_columns') and not c['use_connect']]


def exclusive_parents_service_imports(children_data: list[dict], can_update: bool) -> str:
    """Import lines for the per-child exactly-one-owner helpers the parent
    service calls. Empty when no write child declares x-exclusive-parents. The
    column list is only needed by the update check."""
    return ''.join(
        "\nimport { "
        + (f"EXCLUSIVE_PARENT_COLUMNS as {c['child_pascal']}ExclusiveColumns, " if can_update else '')
        + f"validateExclusiveParents as validate{c['child_pascal']}ExclusiveParents }} "
        f"from '@/lib/{c['name']}/exclusive_parents';"
        for c in _exclusive_check_children(children_data)
    )


def _build_child_exclusive_create_check(children_data: list[dict]) -> str:
    """Exactly-one-owner check for the child rows a parent create writes.
    Prisma sets the owner FK of a nested create to the new parent, so the
    check counts it as filled and judges the other listed columns the item
    supplies (a crafted item that sets another one is rejected)."""
    blocks = []
    for c in _exclusive_check_children(children_data):
        cv, cp = c['child_var'], c['child_pascal']
        owner = ', '.join(f"{o}: true" for o in c['exclusive_owner_columns'])
        blocks.append(
            f"    for (const f of {cv}Items) {{\n"
            f"      validate{cp}ExclusiveParents({{ ...f, {owner} }});\n"
            f"    }}"
        )
    return '\n'.join(blocks)


def _build_child_exclusive_update_check(children_data: list[dict]) -> str:
    """Exactly-one-owner check for the child rows a parent update writes.
    An existing row is judged on its value after the save: the item's value for
    a listed column it supplies, the stored value for one it does not (the
    hidden other-parent columns are never supplied by the grid). A new row is
    judged like a create."""
    blocks = []
    for c in _exclusive_check_children(children_data):
        cv, cp, cm = c['child_var'], c['child_pascal'], c['name']
        select = ', '.join(f"{col}: true" for col in ['id', *c['exclusive_columns']])
        owner = ', '.join(f"{o}: true" for o in c['exclusive_owner_columns'])
        ids, existing = f"_{cv}ExclusiveIds", f"_{cv}ExclusiveRows"
        blocks.append(
            f"    {{\n"
            f"      const {ids} = {cv}Items.map((f) => f.id).filter((x): x is string => Boolean(x));\n"
            f"      const {existing} = new Map(\n"
            f"        ({ids}.length > 0\n"
            f"          ? await tx.{cm}.findMany({{ where: {{ id: {{ in: {ids} }} }}, select: {{ {select} }} }})\n"
            f"          : []\n"
            f"        ).map((r) => [r.id, r as Record<string, unknown>] as const),\n"
            f"      );\n"
            f"      for (const f of {cv}Items) {{\n"
            f"        const item = f as Record<string, unknown>;\n"
            f"        const stored = f.id ? {existing}.get(f.id) : undefined;\n"
            f"        if (!f.id) {{\n"
            f"          validate{cp}ExclusiveParents({{ ...item, {owner} }});\n"
            f"        }} else if (stored) {{\n"
            f"          validate{cp}ExclusiveParents(Object.fromEntries(\n"
            f"            {cp}ExclusiveColumns.map((col) => [col, item[col] !== undefined ? item[col] : stored[col]]),\n"
            f"          ));\n"
            f"        }}\n"
            f"      }}\n"
            f"    }}"
        )
    return '\n'.join(blocks)


def _child_current_value_fallback(c: dict, model: str, id_expr: str, supplied_expr: str | None) -> str:
    """Update-call argument for one write child that keeps the relation
    unchanged when the caller did not supply it (Issue #777).

    update{Parent} treats every child argument as the complete new state
    (`set` for a connect-style relation, delete-missing/update/create for an
    owned child list), so passing `[]` for an omitted field silently cleared
    it. Instead, an omitted field (`supplied_expr` is undefined, or None for
    a caller that can never supply it, e.g. CSV import) is filled with the
    row's current value -- the same state the UI's edit form resubmits when
    the user leaves a relation untouched, so every downstream path in
    update{Parent} sees an input shape it already handles. An explicitly
    supplied list (including `[]`) is passed through unchanged.

    Owned child rows are JSON round-tripped so Decimal/DateTime columns
    arrive as the same string forms the edit form submits.
    """
    pn = c['property_name']
    if c['use_connect']:
        current = (
            f"((await prisma.{model}.findUnique({{ where: {{ id: {id_expr} }}, "
            f"select: {{ {pn}: {{ select: {{ id: true }} }} }} }}))?.{pn}.map((r) => r.id) ?? [])"
        )
    else:
        select = ', '.join(f"{p}: true" for p in c['props_with_id'])
        _csel, _cpath = _child_select(c, f"{{ select: {{ {select} }} }}")
        current = (
            f"(JSON.parse(JSON.stringify((await prisma.{model}.findUnique({{ where: {{ id: {id_expr} }}, "
            f"select: {{ {_csel} }} }})){_cpath} ?? [])))"
        )
    if supplied_expr is None:
        return current
    return f"({supplied_expr} ?? {current})"


def _build_child_assignee_notify_create_code(children_data: list[dict], parent: str, parent_pascal: str) -> str:
    """Trigger #1 (cmd_413 fix) for datagrid-child rows carrying their own
    assignee_id (e.g. receiving_receipt_line.assignee_id under
    receiving_receipt) — the parent-level has_assignee_id notify in
    service.ts.jinja2 only ever inspected the PARENT's own properties, so
    child-row assignment never fired a notification. Mirrors the parent
    pattern: fires after the transaction has committed, self-assign
    skipped. All items in the create-flow array are newly-created rows
    (create-flow child param type carries no `id`), so no per-row diff is
    needed here (contrast with the update-flow version below).
    """
    blocks = []
    for c in children_data:
        # use_connect children (many-to-many / self-referential) are passed
        # as plain `{cv}Ids: string[]` — no per-item object, so no
        # per-item assignee_id to read. Only embedded/nested-create
        # children (own object with scalar fields) apply here.
        if not c.get('has_assignee_id') or c['use_connect']:
            continue
        cv = c['child_var']
        blocks.append(
            f"  for (const f of {cv}Items) {{\n"
            f"    if (f.assignee_id && f.assignee_id !== actorId) {{\n"
            f"      notify(f.assignee_id, 'assigned', {{\n"
            f"        title: 'You were assigned an item on {parent_pascal}',\n"
            f"        href: `/{parent}/view/${{result.id}}`,\n"
            f"        itemType: '{parent}',\n"
            f"        itemId: result.id,\n"
            f"      }});\n"
            f"    }}\n"
            f"  }}"
        )
    return '\n'.join(blocks)


def _build_child_assignee_notify_update_code(children_data: list[dict], parent: str, parent_pascal: str) -> str:
    """Update-flow counterpart of _build_child_assignee_notify_create_code.

    Scope (cmd_413): only newly-added rows in the update call (no `id`) are
    notified, matching the create-flow semantics. Detecting an assignee
    *change* on an already-existing child row would require fetching each
    row's prior assignee_id before the update lands — not implemented here;
    flagged as a follow-up in the cmd_413 report rather than guessed at.
    """
    blocks = []
    for c in children_data:
        # See _build_child_assignee_notify_create_code: use_connect
        # children have no per-item object to read assignee_id from.
        if not c.get('has_assignee_id') or c['use_connect']:
            continue
        cv = c['child_var']
        blocks.append(
            f"  for (const f of {cv}Items) {{\n"
            f"    if (f.id) continue;\n"
            f"    if (f.assignee_id && f.assignee_id !== actorId) {{\n"
            f"      notify(f.assignee_id, 'assigned', {{\n"
            f"        title: 'You were assigned an item on {parent_pascal}',\n"
            f"        href: `/{parent}/view/${{id}}`,\n"
            f"        itemType: '{parent}',\n"
            f"        itemId: id,\n"
            f"      }});\n"
            f"    }}\n"
            f"  }}"
        )
    return '\n'.join(blocks)


def _comment_parent_access_block(parent: str, model: str, key_where: str, op: str,
                                 item_select: str, scope: dict) -> str:
    """Server-side access check shared by the comment add / edit / delete actions.

    A comment write is a write on its parent record, so it runs the same gates the parent's own
    update action runs: the parent row is read through the caller's organization scope (and the
    x-self-only / x-filter-values scope, when declared), an out-of-scope or missing row is
    NOT_FOUND, and requireRecordPermission() then resolves the caller's permission for ``op`` against
    that concrete row. Hiding the composer in the UI is not an enforcement boundary -- a Server
    Action is callable on its own. Assumes ``userId`` is already declared in the enclosing scope.
    """
    where = [key_where]
    prelude = ''
    if scope.get('should_filter_by_org'):
        prelude = (
            "  const _assocOrgs = await getAssociatedOrganizations(userId);\n"
            "  const _assocOrgIds = _assocOrgs.map((o) => o.id);\n"
        )
        where.append(
            "OR: [{ organization_id: { in: _assocOrgIds } }, { organization_id: null }]"
            if scope.get('org_relationship_optional')
            else "organization_id: { in: _assocOrgIds }"
        )
    if scope.get('is_self_only'):
        where.append("creator_id: userId")
    for field, values in sorted((scope.get('filter_values') or {}).items()):
        where.append(f"{field}: {{ in: {json.dumps(list(values))} }}")
    return (
        prelude
        + f"  const parentRow = await prisma.{model}.findFirst({{\n"
        f"    where: {{ {', '.join(where)} }},\n"
        f"    select: {item_select},\n"
        f"  }});\n"
        f"  if (!parentRow) throw new AppError('NOT_FOUND', 'Not found');\n"
        f"  await requireRecordPermission('{parent}', '{op}', parentRow, userId);\n"
    )


def _mention_record_org(comment_has_mention: bool, item_select: str, scope: dict) -> tuple[str, str]:
    """Return (item_select, org_expr) for mention recipient scoping.

    The mention scope axis is the organization of the record the comment belongs to
    (``parentRow``). An entity without an organization column has no scope (``null``);
    otherwise the parent row read selects ``organization_id`` so the recipient filter can
    use it (an empty value means no scope, decided at run time by the filter).
    """
    if not (comment_has_mention and scope.get('should_filter_by_org')):
        return item_select, 'null'
    if 'organization_id' not in item_select:
        item_select = item_select.rstrip()[:-1].rstrip() + ', organization_id: true }'
    return item_select, 'parentRow.organization_id'


def _build_mention_record_resolver(parent: str, model: str, item_select: str, scope: dict) -> str:
    """One entity's entry of the mention candidate search's record lookup.

    Runs the same read gates the entity's own detail page runs (organization scope,
    x-self-only, x-filter-values, then requireRecordPermission) on the record id the client sent, and
    returns the record's organization. A missing or unreadable record resolves to ``null``
    so the search can answer with no candidates instead of leaking any. An entity without an
    organization column resolves to ``{ organizationId: null }``: its mentions are not scoped.
    """
    has_org_column = bool(scope.get('should_filter_by_org'))
    if has_org_column and 'organization_id' not in item_select:
        item_select = item_select.rstrip()[:-1].rstrip() + ', organization_id: true }'
    access = _comment_parent_access_block(parent, model, "id: recordId", 'read', item_select, scope)
    org_expr = 'parentRow.organization_id ?? null' if has_org_column else 'null'
    body = ''.join(('    ' + line if line.strip() else line) for line in access.splitlines(keepends=True))
    return (
        f"  {parent}: async (recordId, userId) => {{\n"
        f"    try {{\n"
        f"{body}"
        f"      return {{ organizationId: {org_expr} }};\n"
        f"    }} catch (error) {{\n"
        f"      if (error instanceof AppError) return null;\n"
        f"      throw error;\n"
        f"    }}\n"
        f"  }},\n"
    )


def _build_comment_actions(comment_children: list[dict], parent: str, model: str, has_assignee_id: bool, comment_has_mention: bool = False,
                           item_select: str = '{ id: true, creator_id: true }', scope: dict | None = None) -> str:
    scope = scope or {}
    item_select, org_expr = _mention_record_org(comment_has_mention, item_select, scope)
    parent_pascal = to_pascal_case(parent)
    recipient_list = (
        "[parentRow.creator_id, parentRow.assignee_id]"
        if has_assignee_id else "[parentRow.creator_id]"
    )
    lines = []
    for c in comment_children:
        child_model   = c['name']
        parent_id_prop = f'{model}_id'
        add_access = _comment_parent_access_block(parent, model, f"id: {parent_id_prop}", 'update', item_select, scope)
        comment_access = _comment_parent_access_block(parent, model, f"id: comment.{parent_id_prop}", 'update', item_select, scope)
        # Mention notifications (cmd_522): encodeMentions() retired from the save
        # path — the client-side picker inserts @[user_id:<id>] markers directly,
        # so the stored message is always the raw client text. Self-mentions are
        # excluded; on update, only newly-added mentions (vs. the prior message)
        # are notified.
        mention_notify_add = (
            f"\n  const mentionedIds = await filterMentionRecipientsToRecordOrg({org_expr}, extractMentionedUserIds(message).filter((mid) => mid !== userId));"
            f"\n  for (const mentionedId of new Set(mentionedIds)) {{"
            f"\n    notify(mentionedId, 'mentioned_in_comment', {{"
            f"\n      title: 'You were mentioned in a {parent_pascal} comment',"
            f"\n      href: `/{parent}/view/${{parentRow.id}}`,"
            f"\n      commentSnippet: message.slice(0, 80),"
            f"\n    }});"
            f"\n  }}"
        ) if comment_has_mention else ""
        update_select = (
            "{ creator_id: true, message: true, " + parent_id_prop + ": true }"
            if comment_has_mention else "{ creator_id: true, " + parent_id_prop + ": true }"
        )
        mention_notify_update = (
            f"\n  const oldIds = new Set(extractMentionedUserIds(comment.message));"
            f"\n  const newIds = extractMentionedUserIds(message);"
            f"\n  const freshMentions = await filterMentionRecipientsToRecordOrg({org_expr}, newIds.filter((mid) => !oldIds.has(mid) && mid !== userId));"
            f"\n  for (const mentionedId of freshMentions) {{"
            f"\n    notify(mentionedId, 'mentioned_in_comment', {{"
            f"\n      title: 'You were mentioned in a {parent_pascal} comment',"
            f"\n      href: `/{parent}/view/${{comment.{parent_id_prop}}}`,"
            f"\n      commentSnippet: message.slice(0, 80),"
            f"\n    }});"
            f"\n  }}"
        ) if comment_has_mention else ""
        lines.append(f"""
export async function add{parent_pascal}Comment({parent_id_prop}: string, message: string): Promise<{{ id: string }}> {{
  const userId = await getSessionUserIdOrThrow();
  await enforceActionRateLimit(userId);
{add_access}  const created = await prisma.{child_model}.create({{
    data: {{ message, {parent_id_prop}, creator_id: userId }},
    select: {{ id: true }},
  }});
  // Trigger #4 (notification design 2026-05-11): notify the entity creator
  // and (if present) assignee; never the commenter themselves.
  const recipients = new Set<string>(
    {recipient_list}.filter((id): id is string => Boolean(id) && id !== userId)
  );
  for (const recipientId of recipients) {{
    notify(recipientId, 'comment_created', {{
      title: 'New comment on {parent_pascal}',
      href: `/{parent}/view/${{parentRow.id}}`,
      commentSnippet: message.slice(0, 80),
    }});
  }}{mention_notify_add}
  revalidatePath('/{parent}');
  return {{ id: created.id }};
}}

export async function update{parent_pascal}Comment(commentId: string, message: string): Promise<void> {{
  const userId = await getSessionUserIdOrThrow();
  await enforceActionRateLimit(userId);
  const comment = await prisma.{child_model}.findUnique({{ where: {{ id: commentId }}, select: {update_select} }});
  if (!comment || comment.creator_id !== userId) {{
    throw new Error('Not authorized to edit this comment');
  }}
{comment_access}  await prisma.{child_model}.update({{ where: {{ id: commentId }}, data: {{ message }} }});{mention_notify_update}
  revalidatePath('/{parent}');
}}

export async function delete{parent_pascal}Comment(commentId: string): Promise<void> {{
  const userId = await getSessionUserIdOrThrow();
  await enforceActionRateLimit(userId);
  const comment = await prisma.{child_model}.findUnique({{ where: {{ id: commentId }}, select: {{ creator_id: true, {parent_id_prop}: true }} }});
  if (!comment) return;
{comment_access}  if (comment.creator_id !== userId) {{
    await requireRecordPermission('{parent}', 'delete', parentRow, userId);
  }}
  await prisma.{child_model}.delete({{ where: {{ id: commentId }} }});
  revalidatePath('/{parent}');
}}""")

    return '\n'.join(lines)


def _build_comment_actions_bridge(parent: str, model: str, has_assignee_id: bool, comment_has_mention: bool = False,
                                  item_select: str = '{ id: true, creator_id: true }', scope: dict | None = None) -> str:
    """Generate comment actions using the shared commentable bridge (single comment table)."""
    scope = scope or {}
    item_select, org_expr = _mention_record_org(comment_has_mention, item_select, scope)
    parent_pascal = to_pascal_case(parent)
    recipient_list = (
        "[parentRow.creator_id, parentRow.assignee_id]"
        if has_assignee_id else "[parentRow.creator_id]"
    )
    # Mention notifications (cmd_522): encodeMentions() retired from the save
    # path — see _build_comment_actions for the rationale. The bridge variant
    # has no direct parent FK on the comment row (only commentable_id), so the
    # update path resolves the parent row (through the access check) for the href.
    mention_notify_add = (
        f"\n  const mentionedIds = await filterMentionRecipientsToRecordOrg({org_expr}, extractMentionedUserIds(message).filter((mid) => mid !== userId));"
        f"\n  for (const mentionedId of new Set(mentionedIds)) {{"
        f"\n    notify(mentionedId, 'mentioned_in_comment', {{"
        f"\n      title: 'You were mentioned in a {parent_pascal} comment',"
        f"\n      href: `/{parent}/view/${{parentRow.id}}`,"
        f"\n      commentSnippet: message.slice(0, 80),"
        f"\n    }});"
        f"\n  }}"
    ) if comment_has_mention else ""
    update_select = (
        "{ creator_id: true, message: true, commentable_id: true }"
        if comment_has_mention else "{ creator_id: true, commentable_id: true }"
    )
    mention_notify_update = (
        f"\n  const oldIds = new Set(extractMentionedUserIds(comment.message));"
        f"\n  const newIds = extractMentionedUserIds(message);"
        f"\n  const freshMentions = await filterMentionRecipientsToRecordOrg({org_expr}, newIds.filter((mid) => !oldIds.has(mid) && mid !== userId));"
        f"\n  for (const mentionedId of freshMentions) {{"
        f"\n    notify(mentionedId, 'mentioned_in_comment', {{"
        f"\n      title: 'You were mentioned in a {parent_pascal} comment',"
        f"\n      href: `/{parent}/view/${{parentRow.id}}`,"
        f"\n      commentSnippet: message.slice(0, 80),"
        f"\n    }});"
        f"\n  }}"
    ) if comment_has_mention else ""
    add_access = _comment_parent_access_block(parent, model, "commentable_id", 'update', item_select, scope)
    comment_access = _comment_parent_access_block(parent, model, "commentable_id: comment.commentable_id", 'update', item_select, scope)
    return f"""
export async function add{parent_pascal}Comment(commentable_id: string, message: string): Promise<{{ id: string }}> {{
  const userId = await getSessionUserIdOrThrow();
  await enforceActionRateLimit(userId);
{add_access}  const created = await createComment({{ message, commentable_id, creator_id: userId }});
  // Trigger #4 (notification design 2026-05-11): notify the entity creator
  // and (if present) assignee; never the commenter themselves.
  const recipients = new Set<string>(
    {recipient_list}.filter((id): id is string => Boolean(id) && id !== userId)
  );
  for (const recipientId of recipients) {{
    notify(recipientId, 'comment_created', {{
      title: 'New comment on {parent_pascal}',
      href: `/{parent}/view/${{parentRow.id}}`,
      commentSnippet: message.slice(0, 80),
    }});
  }}{mention_notify_add}
  revalidatePath('/{parent}');
  return {{ id: created.id }};
}}

export async function update{parent_pascal}Comment(commentId: string, message: string): Promise<void> {{
  const userId = await getSessionUserIdOrThrow();
  await enforceActionRateLimit(userId);
  const comment = await prisma.comment.findUnique({{ where: {{ id: commentId }}, select: {update_select} }});
  if (!comment || comment.creator_id !== userId) {{
    throw new Error('Not authorized to edit this comment');
  }}
{comment_access}  await updateComment(commentId, {{ message }});{mention_notify_update}
  revalidatePath('/{parent}');
}}

export async function delete{parent_pascal}Comment(commentId: string): Promise<void> {{
  const userId = await getSessionUserIdOrThrow();
  await enforceActionRateLimit(userId);
  const comment = await prisma.comment.findUnique({{ where: {{ id: commentId }}, select: {{ creator_id: true, commentable_id: true }} }});
  if (!comment) return;
{comment_access}  if (comment.creator_id !== userId) {{
    await requireRecordPermission('{parent}', 'delete', parentRow, userId);
  }}
  await deleteComment(commentId);
  revalidatePath('/{parent}');
}}"""


# ---------------------------------------------------------------------------
# Selection targets (page_new, page_edit)
# ---------------------------------------------------------------------------

def _get_selection_targets(children_raw: list[dict], parent_rels_raw: list[dict],
                           schema: dict, model: str = '') -> list[str]:
    model_props = _raw_def(model, schema).get('properties', {})
    m2m_targets = [
        c['relationship']['target']
        for c in children_raw
        if (c.get('relationship') or {}).get('type') == 'many-to-many'
    ]
    optional_fk_list_targets = [
        c['name'] for c in children_raw
        if (c.get('output_type') == 'list'
            and (c.get('relationship') or {}).get('type') != 'many-to-many'
            and is_optional_fk_to_parent(_raw_def(c['name'], schema), model))
    ]
    many_to_one_targets = [
        r['target']
        for r in parent_rels_raw
        if (model_props.get(r['prop_name'], {}).get('x-relationship') or {}).get('type') == 'many-to-one'
    ]

    # `r['target'] != child_raw['name']`: a self-referencing child (e.g.
    # goods_receipt_line's parent_line_id -> goods_receipt_line) must not
    # add its own name as a "selection target" -- that produced a dead
    # initial{Child}s/search{Child}Options FormUpsertProps param pair
    # nothing in the generated FormUpsert component ever used (found via
    # subtask_1047g's empirical fixture verification; same child_rels-style
    # root cause as context.py's own child_rels_early -> import_targets/
    # all_option_targets fix, a separate downstream consumer of the same
    # "collect each non-list child's own m2o relations" pattern).
    child_entity_rel_targets = []
    for child_raw in children_raw:
        output_type  = child_raw.get('output_type')
        relationship = child_raw.get('relationship') or {}
        if output_type in ('list', 'comments') or relationship.get('type') == 'many-to-many':
            continue
        child_def = _raw_def(child_raw['name'], schema)
        if child_def.get('properties'):
            parent_fk_props = resolve_parent_fk_props(child_raw, child_def, model)
            child_entity_rel_targets.extend(
                r['target'] for r in get_parent_relationships(child_def)
                if r['prop_name'] not in parent_fk_props
                and r['target'] != child_raw['name']
                and ((child_def.get('properties', {}).get(r['prop_name'], {}).get('x-relationship') or {}).get('type') == 'many-to-one')
            )

    return _dedupe_ordered([*m2m_targets, *optional_fk_list_targets, *many_to_one_targets, *child_entity_rel_targets])


# ---------------------------------------------------------------------------
# Page list helpers
# ---------------------------------------------------------------------------

def _has_string_labels(enum_values: list) -> bool:
    return any(isinstance(v, str) and not str(v).lstrip('-').isdigit() for v in enum_values)


def _int_enum_option(v, i: int) -> str:
    if isinstance(v, (int, float)):
        return f"{{ value: {int(v)}, label: '{v}' }}"
    n = str(v)
    try:
        float(n)
        return f"{{ value: {n}, label: '{v}' }}"
    except ValueError:
        return f"{{ value: {i}, label: '{v}' }}"


# ---------------------------------------------------------------------------
# FormUpsert field categorisation
# ---------------------------------------------------------------------------

def _categorize_form_fields(filtered_props: dict, parent_rels_raw: list[dict],
                            generate_config: dict,
                            one_to_one_fk_props: set | None = None,
                            direct_attachment_fk_props: set | None = None) -> dict:
    rel_prop_names = {r['prop_name'] for r in parent_rels_raw}
    _oto_fk = one_to_one_fk_props or set()
    _direct_attachment_fk = direct_attachment_fk_props or set()
    # Exclude *able_id FKs with no x-relationship (system-managed internal bridge FKs,
    # e.g. inventory_transactionable_id). Mirrors form_view_context's bridge_fk_no_rel_props.
    _bridge_fk_no_rel = {
        k for k in filtered_props
        if k.endswith('able_id') and not filtered_props[k].get('x-relationship')
        and k not in rel_prop_names
    }
    parent_props = [
        k for k in filtered_props
        if k not in _EXCLUDE_ID_TS and k != 'id'
        and k not in rel_prop_names and k not in _oto_fk and k not in _bridge_fk_no_rel
        and k not in _direct_attachment_fk
    ]

    custom_upsert = []
    date_time     = []
    number        = []
    decimal       = []
    enum_integer  = []
    enum_string   = []
    image         = []
    link_uri      = []
    file_uri      = []
    boolean       = []
    entity_select = []
    text          = []

    for p in parent_props:
        defn   = filtered_props[p]
        actual = _get_actual_type(defn)
        fmt    = defn.get('format')
        xc     = defn.get('x-custom-component', {})
        if isinstance(xc, dict) and isinstance(xc.get('target'), list) and 'upsert' in xc['target']:
            custom_upsert.append(p)
            continue
        if actual == 'string' and fmt in ('date', 'date-time', 'time'):
            date_time.append(p)
        elif actual in ('integer', 'number') and isinstance(defn.get('enum'), list):
            enum_integer.append(p)
        elif actual in ('integer', 'number'):
            number.append(p)
        elif actual == 'boolean':
            boolean.append(p)
        elif actual == 'string' and fmt == 'uri':
            _kind = get_uri_kind(defn)
            if _kind == 'link':
                link_uri.append(p)
            elif _kind == 'file':
                file_uri.append(p)
            else:
                image.append(p)
        elif actual == 'string' and defn.get('x-entity-select'):
            entity_select.append(p)
        elif actual == 'string' and isinstance(defn.get('enum'), list):
            enum_string.append(p)
        elif actual == 'string' and defn.get('_prisma_decimal_type'):
            # Decimal fields are exposed as JSON type "string" (precision
            # preservation -- no JS float rounding), but still render as a
            # numeric-styled input rather than falling through to plain text.
            decimal.append(p)
        else:
            text.append(p)

    return {
        'custom_upsert': custom_upsert,
        'date_time': date_time,
        'number': number,
        'decimal': decimal,
        'enum_integer': enum_integer,
        'enum_string': enum_string,
        'image': image,
        'link_uri': link_uri,
        'file_uri': file_uri,
        'boolean': boolean,
        'entity_select': entity_select,
        'text': text,
    }


# ---------------------------------------------------------------------------
# Entity select options helper
# ---------------------------------------------------------------------------

def _get_entity_options(schema: dict) -> list[dict]:
    """Returns the `x-entity-select` options: {value, label, key} for every generated entity, plus `audit_log`.

    `audit_log` is the one system table a Permission row can name although it is not a schema definition
    (`getModelPermissions` answers for it by name), so it is appended after the generated entities. Entities
    without generated pages (`approval_request`, `comment`, ...) are not offered: they are not permission or
    approval targets. `label` is the English fallback; `key` is the `EntityLabel` dictionary key the screens
    display it with. The stored value is always the entity name.
    """
    from generate_types import extract_entities
    names = [e['parent'] for e in extract_entities(schema)] + ['audit_log']
    options = []
    seen = set()
    for name in names:
        if name not in seen:
            seen.add(name)
            options.append({'value': name, 'label': to_title_case(name), 'key': to_camel_case(name)})
    return options


# ---------------------------------------------------------------------------
# Main builder
# ---------------------------------------------------------------------------

_PRISMA_SCALAR_FOR_JSON_TYPE = {
    'string': 'String', 'boolean': 'Boolean', 'integer': 'Int', 'number': 'Float',
}


def _anonymize_scrub_value(field_name: str, prop_def: dict, pii_type: str,
                           actual_type: str | None, required: list) -> str:
    """TypeScript expression anonymizeUser() writes into one x-pii column.

    The column type and nullability come from the parsed Prisma `user` model
    when it is registered (the schema.prisma column is what rejects a wrong
    value), and from the JSON schema property otherwise. A column that cannot
    take a value fitting its type and nullability fails generation, because
    the scrub would otherwise roll the whole erasure back at run time.
    """
    pf = (_prisma_models.get('user').fields.get(field_name)
          if _prisma_models.get('user') else None)
    is_fk = bool(prop_def.get('x-relationship'))
    if pf is not None:
        prisma_type, nullable = pf.prisma_type, pf.nullable
    else:
        prisma_type = _PRISMA_SCALAR_FOR_JSON_TYPE.get(actual_type or 'string', 'unknown')
        if prisma_type == 'String' and prop_def.get('format') in ('date', 'date-time', 'time'):
            prisma_type = 'DateTime'
        types = prop_def.get('type')
        nullable = (
            (isinstance(types, list) and 'null' in types)
            or bool(prop_def.get('nullable'))
            or field_name not in required
        )

    if field_name == 'email':
        return 'placeholderEmail'
    if prisma_type == 'Boolean':
        return 'false'
    if prisma_type == 'String' and not is_fk and pii_type == 'direct':
        return "'[deleted]'"
    if nullable and prisma_type != 'Json':
        return 'null'
    raise ValueError(
        f"x-pii on user.{field_name} (x-pii: {pii_type}) cannot be scrubbed: the column is "
        f"{'a ' + prisma_type if prisma_type != 'unknown' else 'of an unknown type'}"
        f"{' and not nullable' if not nullable else ''}, and no scrub value fits it. "
        f"Make the column nullable, or set x-pii: none to leave it untouched."
    )


def build_anonymize_user_context(schema: dict) -> dict:
    """Build context for anonymize_user.ts generation.

    Extracts x-pii annotated fields from the user entity definition and computes
    the pii_data_block string (pre-formatted TypeScript lines for the data: {} block).

    Fields not in json_schema but present in schema.prisma (emailVerified, mfa_secret)
    are hardcoded after 'image_id' to match the canonical scrub order. API keys are
    rows of their own (api_key) and are deleted by the template itself.

    Returns:
        has_pii_user: bool — True when the user entity has at least one x-pii field.
        pii_data_block: str — pre-formatted TypeScript lines for the data block.
        scrubs_avatar: bool — True when image_id (the avatar attachment FK) is scrubbed.
        pii_fields: list — [{name, pii_type, field_type, scrub_value}] for each x-pii field.
    """
    user_def = _raw_def('user', schema)
    if not isinstance(user_def, dict):
        return {'has_pii_user': False, 'pii_data_block': '', 'pii_fields': []}

    props = user_def.get('properties', {}) or {}

    pii_fields = []
    for field_name, prop_def in props.items():
        if not isinstance(prop_def, dict):
            continue
        pii_type = prop_def.get('x-pii')
        if pii_type is None or pii_type == 'none':
            continue  # 'none' documents "no PII": the column is left untouched

        actual_type = _get_actual_type(prop_def)
        scrub_value = _anonymize_scrub_value(
            field_name, prop_def, pii_type, actual_type, user_def.get('required') or [],
        )

        pii_fields.append({
            'name': field_name,
            'pii_type': pii_type,
            'field_type': actual_type or 'string',
            'scrub_value': scrub_value,
        })

    if not pii_fields:
        return {'has_pii_user': False, 'pii_data_block': '', 'pii_fields': []}

    # Build the data block lines (10-space indent matches `data: {` nesting in template).
    # Prisma-only fields (emailVerified, mfa_secret) are inserted after
    # 'image_id' to match the canonical hand-written order (cmd_793: this
    # anchor used to be 'image', back when it was a plain string column --
    # renamed alongside the field itself when it became a direct-attachment
    # FK, or this insertion point silently falls through to the
    # end-of-loop fallback below instead).
    INDENT = '          '
    # These columns are Prisma only (not in json_schema), so no x-pii annotation
    # can reach them; they are always cleared with the account. The user's API
    # keys are rows of their own (api_key), deleted by the template (Issue #1124).
    _ANONYMIZE_PRISMA_ONLY_SCRUBS = [
        f"{INDENT}emailVerified: null,",
        f"{INDENT}mfa_secret: null,",
    ]
    lines = []
    prisma_only_inserted = False
    for f in pii_fields:
        lines.append(f"{INDENT}{f['name']}: {f['scrub_value']},")
        if f['name'] == 'image_id' and not prisma_only_inserted:
            lines.extend(_ANONYMIZE_PRISMA_ONLY_SCRUBS)
            prisma_only_inserted = True

    if not prisma_only_inserted:
        lines.extend(_ANONYMIZE_PRISMA_ONLY_SCRUBS)

    lines.append(f"{INDENT}anonymized_at: anonymizedAt,")
    lines.append(f"{INDENT}invalidated_at: invalidatedAt,")

    return {
        'has_pii_user': True,
        'scrubs_avatar': any(f['name'] == 'image_id' for f in pii_fields),
        'pii_data_block': '\n'.join(lines),
        'pii_fields': pii_fields,
    }


def build_context(entity: dict, schema: dict, has_reactions: bool = False) -> dict:
    parent      = entity['parent']
    model       = entity['model']
    def_key     = entity['definition_key']
    gen_cfg     = entity.get('generate_config', {})
    children_raw = entity.get('children', [])

    parent_pascal = to_pascal_case(parent)
    parent_camel  = to_camel_case(parent)

    # model_def is the raw entity backing `model` — scalar/FK properties,
    # x-gdpr-mode etc. all live there. Prefer the '__'-prefixed raw form;
    # fall back to the bare view for entities with no raw counterpart (e.g.
    # 'setting', which proxies the 'user' view). x-readonly-fields is the
    # exception — it lives on the view entity itself (`def_key`), not here;
    # see `_ro_from_entity` below.
    model_def      = schema['definitions'].get(f'__{model}', {}) or schema['definitions'].get(model, {})
    # x-state-machines (Issue #696, Stage 1 PR1): a top-level pointer map,
    # `{model}.{field}: path/to.mmd` (state-transition-generator-design.md's
    # input-placement section, finalized Option B). Exposed here as a plain
    # field-name set so downstream code/templates can query "is this field
    # governed by a state machine" without re-parsing the pointer map
    # themselves.
    _state_machine_field_to_path: dict[str, str] = {
        _key.split('.', 1)[1]: _path
        for _key, _path in (schema.get('x-state-machines') or {}).items()
        if '.' in _key and _key.split('.', 1)[0] == model
    }
    state_machine_fields = set(_state_machine_field_to_path)

    # state_machine_diagrams / state_machine_field_list (Issue #696, Stage 1
    # PR2b): the parsed contents (states/edges/initial/terminal) of each
    # governed field's .mmd diagram, plain-dict-shaped for direct `| tojson`
    # template consumption -- feeds state_machine_transitions below, which
    # generate.py collects across every model into the single runtime
    # gatekeeper table, lib/state_transitions.ts. Re-parses rather than
    # reusing validate.py's own parse pass --
    # build_context() and validate_schema() are separate, non-communicating
    # entry points in this generator's pipeline (see validate.py's own path-
    # resolution comment on x-state-machines for the same cwd-relative
    # convention followed here) -- but trusts the result is well-formed
    # without re-running 己's reachability/dead-end/duplicate/stale-ref/
    # Case-D checks: generate-code always runs validate_schema() before
    # build_context() (see generate.py), so a ParseError reaching here means
    # build_context() was invoked without that precondition (e.g. directly
    # from a test) -- raised as a hard error rather than silently degrading,
    # matching this module's existing "trust validated input" convention.
    state_machine_diagrams: dict[str, dict] = {}
    for _sm_field, _sm_path in _state_machine_field_to_path.items():
        _sm_parsed = parse_state_machine_diagram(Path(_sm_path).read_text())
        if isinstance(_sm_parsed, ParseError):
            raise ValueError(
                f"build_context: x-state-machines['{model}.{_sm_field}']: "
                f"'{_sm_path}' failed to parse ({_sm_parsed.message}) -- "
                f"validate_schema() should have caught this before "
                f"generate-code reached build_context()."
            )
        state_machine_diagrams[_sm_field] = {
            'states': sorted(_sm_parsed.states),
            'edges': sorted(_sm_parsed.edges),
            'initial_states': sorted(_sm_parsed.initial_states),
            'terminal_states': sorted(_sm_parsed.terminal_states),
        }
    state_machine_field_list = sorted(state_machine_fields)

    # state_machine_approval_edges (Issue #696, Stage 1 PR2b; design doc 丙's
    # composition law): per governed field ALSO governed by this entity's own
    # x-approval submit_on, the small fixed set of (fromState, toState) pairs
    # x-approval itself considers legal -- see
    # derive_approval_legal_transition_edges()'s docstring for why this is a
    # pair-level set, not Case D's flat value-level set. A field absent from
    # this dict is either not x-approval-governed at all, or is governed by
    # a DIFFERENT field's x-approval submit_on -- either way, no AND-
    # composition applies to it (assertTransitionAllowed{{Field}}() skips
    # the x-approval check entirely when its own field key is absent here).
    state_machine_approval_edges: dict[str, list] = {}
    for _sm_field in state_machine_field_list:
        _sm_appr_edges = derive_approval_legal_transition_edges(model_def, _sm_field)
        if _sm_appr_edges is not None:
            state_machine_approval_edges[_sm_field] = sorted(_sm_appr_edges)

    # state_machine_transitions (Issue #696, Stage 1 PR2b): one entry per
    # governed field, template-ready -- field/field_pascal/field_upper
    # names and edges/approval_edges pre-serialized to JSON strings in
    # Python, rather than applying `pascal_case`/`tojson` filters inside
    # the template's own `{% for %}` loop. Deliberate: those are custom
    # filters this generator registers on ITS OWN jinja2.Environment
    # (generate.py's _make_env()), but several existing tests render these
    # same two templates through a bare `jinja2.Environment()` of their
    # own (no custom filters registered) -- Jinja2 validates a filter
    # name's existence at template COMPILE time for any filter reference
    # inside a `{% for %}` loop, even one that never executes at render
    # time (confirmed directly: a bare `{% if %}`-guarded filter reference
    # compiles fine against an empty list, but the identical filter
    # reference inside a nested `{% for %}` loop raises
    # TemplateAssertionError at compile time regardless of the loop
    # iterating zero times) -- so those tests' compilation of service.ts.
    # jinja2/service_validation.ts.jinja2 would break the moment either
    # template used `| pascal_case` or `| tojson` inside this loop, even
    # for a schema with zero state-transition-governed fields at all.
    state_machine_transitions: list[dict] = [
        {
            'field': _sm_field,
            'field_pascal': to_pascal_case(_sm_field),
            'field_upper': _sm_field.upper(),
            'edges_json': json.dumps([list(e) for e in state_machine_diagrams[_sm_field]['edges']]),
            'approval_edges_json': (
                json.dumps([list(e) for e in state_machine_approval_edges[_sm_field]])
                if _sm_field in state_machine_approval_edges else None
            ),
            # initial_states_json (cmd_1139): the diagram's own
            # `[*] --> state` declared initial state(s), for
            # assertInitialStateAllowed()'s create-time check in
            # lib/state_transitions.ts -- a sibling judgment to
            # assertTransitionAllowed() that runs when currentId === null
            # (no prevRow to read a fromState off of).
            'initial_states_json': json.dumps(list(state_machine_diagrams[_sm_field]['initial_states'])),
        }
        for _sm_field in state_machine_field_list
    ]

    # is_approvable / approval_config (cmd_1154, ai-agent-integration-
    # design.md §2/§3): whether this entity declares x-approval at all,
    # and -- when it does -- the static shape of its submit/approve/
    # reject/withdraw flow (which field/value each stage writes, whether
    # rejection is terminal). Every other x-approval-derived value
    # already computed in this function answers a narrower question
    # (write_locked_values: "which VALUES are locked";
    # state_machine_approval_edges: "which state-machine EDGES does
    # x-approval additionally permit") -- none of them expose the plain
    # fact "is this entity approval-governed at all", independent of
    # whether it also happens to have an x-state-machines diagram. Feeds
    # doc_entity.md.jinja2's Constraints section. Row-level truth ("is
    # THIS row submittable right now") is deliberately NOT here -- that
    # is a runtime capabilities endpoint's job, not a static spec's.
    _x_approval_raw = approval_key.get(model_def)
    is_approvable = bool(_x_approval_raw)
    approval_config: dict | None = None
    if _x_approval_raw:
        _appr_entity_props = model_def.get('properties', {})
        _appr_submit_field, _appr_submit_value = resolve_approval_submit_on(model_def)
        _appr_on_approved = _x_approval_raw.get('on_approved') or {}
        _appr_on_rejected = _x_approval_raw.get('on_rejected') or {}
        _appr_on_withdrawn = _x_approval_raw.get('on_withdrawn') or {}
        approval_config = {
            'submit_field': _appr_submit_field,
            'submit_value': _appr_submit_value,
            'on_approved_set_fields': resolve_set_fields(
                _appr_entity_props, _appr_on_approved.get('set_fields') or {},
            ),
            'on_rejected_set_fields': resolve_set_fields(
                _appr_entity_props, _appr_on_rejected.get('set_fields') or {},
            ),
            'on_rejected_terminal': bool(_appr_on_rejected.get('terminal')),
            'on_withdrawn_set_fields': resolve_set_fields(
                _appr_entity_props, _appr_on_withdrawn.get('set_fields') or {},
            ),
        }

    # Inject parent-side bridge FK props synthesized from new-form x-bridge declarations
    # on child entities that list this model as a parent. These FKs look like
    # one-to-one_bridge relations so the existing OTO machinery handles auto-create/include.
    _parent_bridge_fks = collect_parent_bridge_fk_props(model, schema)
    if _parent_bridge_fks:
        model_def = {
            **model_def,
            'properties': {**model_def.get('properties', {}), **_parent_bridge_fks},
        }
    filtered_props = filter_fields(model_def.get('properties', {}), gen_cfg.get('fields'))

    # write_only_field_names (cmd_801, widened in subtask_810e): credential-
    # material fields (e.g. password, api_key) that must never leave the
    # server on a read path. get{{Parent}}Detail() (getters.ts.jinja2)
    # strips these from its returned object before it reaches either the
    # REST API JSON response or the view page's server data — see
    # is_write_only_prop()'s docstring for why this is scoped to string
    # fields with no 'view' target.
    #
    # Computed from model_def's full properties, NOT filtered_props: the
    # Prisma query in get{{Parent}}Detail() (getters.ts.jinja2) has no
    # `select` clause, so it fetches every column on the row regardless of
    # x-generate.fields — an entity whose fields allowlist omits a
    # write-only column (e.g. this repo's own `user` entity: fields:
    # [name, image_id, roles], password/api_key excluded) made
    # write_only_field_names compute empty from filtered_props, so the
    # `{% if write_only_field_names %}` destructure never fired and the
    # unconditional `...{{ parent_camel }}` spread returned the raw
    # password hash and api_key straight through GET /api/user/{id}
    # (subtask_810e, confirmed by curl — verbatim the same root cause
    # subtask_810d found and fixed for proj_a). filter_fields only trims
    # what later stages *render*; it was never a safe basis for what a
    # select-less query has already fetched.
    write_only_field_names = get_write_only_field_names(model_def.get('properties', {}))

    # decimal_field_names: fields backed by a Prisma `Decimal` column
    # (schema_deriver._prisma_decimal_type marker). Prisma Client returns
    # these as decimal.js `Decimal` instances, not plain JS values -- passed
    # unconverted across the Server-to-Client Component boundary (a
    # getters.ts return value consumed by a 'use client' component such as
    # FormUpsert/DataGrid), React's serialization rejects the class instance.
    # Every getters.ts read path that can reach a client prop must convert to
    # string first; see decimal_display_columns / parent_mapping below.
    decimal_field_names: list[str] = [
        k for k, v in filtered_props.items()
        if isinstance(v, dict) and v.get('_prisma_decimal_type')
    ]

    # x-server-value: server-computed field values the client can never set directly
    # (cmd_556/cmd_565). Accepts the legacy string form `"actor"` (client value
    # always discarded, actorId written unconditionally) or the dict form
    # `{source: actor, override_permission: <Operation>}` (cmd_565 revision):
    # an actor holding `override_permission` may supply an explicit value that is
    # accepted as-is; anyone else's supplied value is silently replaced with
    # actorId (not rejected — the request still succeeds as *their own* action).
    # Only source 'actor' is implemented today; other sources (e.g. a future
    # 'org'/'now') are simply skipped here as an unrecognized declaration would
    # otherwise silently disable the field's protection.
    _server_value_fields_raw: dict[str, dict] = {}
    for _svfn, _svfp in filtered_props.items():
        if not isinstance(_svfp, dict):
            continue
        _sv_raw = _svfp.get('x-server-value')
        if _sv_raw is None:
            continue
        if isinstance(_sv_raw, str):
            _sv_source, _sv_override = _sv_raw, None
        elif isinstance(_sv_raw, dict):
            _sv_source, _sv_override = _sv_raw.get('source'), _sv_raw.get('override_permission')
        else:
            continue
        if _sv_source != 'actor':
            continue
        _server_value_fields_raw[_svfn] = {'override_permission': _sv_override}
    _server_value_prop_names: set[str] = set(_server_value_fields_raw)
    _server_value_no_override_props: set[str] = {
        fn for fn, meta in _server_value_fields_raw.items() if not meta['override_permission']
    }

    # Mention fields: fields annotated with x-mention: true (Phase 2 template generation).
    mention_fields: list[str] = [
        fn for fn, fp in filtered_props.items()
        if isinstance(fp, dict) and fp.get('x-mention') is True
    ]

    # GDPR mode: field-level x-gdpr-mode annotations (default 'both' when absent).
    # Model-level x-gdpr-mode overrides the per-field default when set.
    model_gdpr_mode: str = model_def.get('x-gdpr-mode', 'both')
    gdpr_mode_fields: dict[str, str] = {
        fn: fp.get('x-gdpr-mode', 'both')
        for fn, fp in filtered_props.items()
        if isinstance(fp, dict) and fp.get('x-gdpr-mode') is not None
    }

    # Collect explicit readonly fields: x-readonly per-field OR x-readonly-fields entity-level.
    # x-server-value fields are always readonly too (server-computed, never
    # client-editable through the normal form path).
    #
    # x-readonly-fields is read from the VIEW entity itself
    # (schema['definitions'][def_key]), not model_def (cmd_874
    # subtask_874d) — model_def is the shared raw entity backing every
    # view of this Prisma model, and build_user_schema.py used to copy a
    # view's x-readonly-fields declaration onto it, so one proxy view's
    # declaration silently applied to every other view sharing the same
    # raw model. Per-property x-readonly (below, _ro_from_props) is
    # deliberately unchanged: properties themselves live on the raw
    # entity, so a per-property flag is inherently model/raw-wide by
    # design, not something this fix rescopes.
    _view_entry = schema['definitions'].get(def_key, {}) or {}
    _ro_from_entity: set[str] = set(_view_entry.get('x-readonly-fields') or [])
    # Fail closed (cmd_642): every x-readonly-fields entry must name an actual
    # property. Downstream consumers (this function's readonly_fields_api
    # filter, and generators.py's FormUpsert readonly-field loop) both silently
    # skip entries that don't match filtered_props — an unresolved name used to
    # leave the field fully editable with no error (fail open), defeating the
    # readonly declaration. A common miswrite is the relation name instead of
    # the FK property (e.g. 'parent_goods_receipt_line' instead of
    # 'parent_goods_receipt_line_id').
    _unresolved_ro = sorted(_ro_from_entity - set(filtered_props))
    if _unresolved_ro:
        raise ValueError(
            f"x-readonly-fields on '{model}' references unknown propert"
            f"{'y' if len(_unresolved_ro) == 1 else 'ies'}: {_unresolved_ro}. "
            "Each entry must be an exact property name (e.g. the FK column "
            "'parent_goods_receipt_line_id', not the relation name "
            "'parent_goods_receipt_line')."
        )
    _ro_from_props: set[str] = {
        fn for fn, fp in filtered_props.items()
        if isinstance(fp, dict) and fp.get('x-readonly')
    }
    # x-payment: the entity's own `stripe_price_id` is what every record is
    # charged at, so it is never client input -- the column's default supplies
    # it. Added here (not declared by the schema author) so it rides the same
    # exclusion as x-readonly-fields. A Price on a *related* entity is not this
    # entity's column and needs nothing here.
    _ro_from_payment: set[str] = (
        {PAYMENT_PRICE_ID_FIELD}
        if model_def.get('x-payment') is True and PAYMENT_PRICE_ID_FIELD in filtered_props
        else set()
    )
    readonly_fields: list[str] = sorted(
        _ro_from_entity | _ro_from_props | _server_value_prop_names | _ro_from_payment
    )
    # API route: select clause string and field list for AP-3=B readonly reject check.
    _api_ro_in_props = [f for f in readonly_fields if f in filtered_props]
    readonly_fields_api: list[str] = _api_ro_in_props
    readonly_fields_api_select: str | None = (
        '{ ' + ', '.join(f'{f}: true' for f in _api_ro_in_props) + ' }'
        if _api_ro_in_props else None
    )
    # CREATE-time reject list (cmd_565): unlike PUT's AP-3=B (compare against
    # the persisted row), POST has no existing row to compare against — any
    # client-submitted value for a plain readonly field is rejected outright.
    # x-server-value fields are excluded here: they have their own dedicated
    # resolution (silently discarded for the plain-actor form, permission-gated
    # override for the dict form) rather than a hard reject.
    readonly_fields_create_reject: list[str] = [
        f for f in readonly_fields_api if f not in _server_value_prop_names
    ]

    # Value-level lockdown: per field, the values only the system may
    # write — union of x-approval.on_approved/on_rejected set_fields and
    # explicit x-write-locked-values declarations. Field-scoped (locks a
    # value, not the whole field — CREATE still needs values like pending)
    # and per-entity (a value locked here may be ordinary elsewhere) — see
    # derive_write_locked_values for the full reasoning.
    #
    # x-write-locked-values itself is VIEW-scoped, not raw-wide (cmd_1032):
    # a proxy view does not inherit the canonical screen's own declaration
    # by default, but may declare its own. See
    # derive_write_locked_values_for_view's docstring for the full
    # canonical-vs-proxy reasoning (identical raw/view resolution problem
    # as x-readonly-fields above, applied to this different key).
    write_locked_values: dict[str, list] = derive_write_locked_values_for_view(
        model, model_def, _view_entry, schema,
    )
    write_locked_fields: list[str] = sorted(write_locked_values)
    # Select clause to fetch an existing row's current values for the
    # write-locked fields, so UPDATE / CSV-import UPDATE can allow a
    # no-op resubmission of the value a record already holds without
    # treating it as a lockdown violation (mirrors the readonly_fields_api
    # / readonly_fields_api_select current-value-comparison pattern above).
    write_locked_values_select: str | None = (
        '{ ' + ', '.join(f'{f}: true' for f in write_locked_fields) + ' }'
        if write_locked_fields else None
    )

    # Config flags
    can_create = gen_cfg.get('new',    True) is not False
    can_update = gen_cfg.get('edit',   True) is not False
    can_delete = gen_cfg.get('delete', True) is not False
    can_list   = gen_cfg.get('list',   True) is not False
    can_view   = gen_cfg.get('view',   True) is not False
    can_api    = gen_cfg.get('api', False)
    can_export = gen_cfg.get('export', True) is not False  # cmd_330

    # invalidate flag: accepts bool or {enabled, handler, module}
    _inv = gen_cfg.get('invalidate', False)
    if isinstance(_inv, dict):
        can_invalidate    = bool(_inv.get('enabled', False))
        invalidate_handler = _inv.get('handler', '')
        invalidate_module  = _inv.get('module', '')
    else:
        can_invalidate    = bool(_inv)
        invalidate_handler = ''
        invalidate_module  = ''

    # Parent relationships (many-to-one) — all of them, not deduplicated by target.
    # Both selector and auto-create one-to-one relations are excluded here:
    # selector OTO is re-added through `selector_oto_rels` (autocomplete UI),
    # and auto-create OTO (commentable/approvable bridges) is handled through
    # `auto_create_oto_rels` (pre-create in transaction + nested include).
    # Leaving them in `parent_rels_raw` would produce duplicate relation fields,
    # duplicate includes, and bogus import/option types.
    merged_def    = {**model_def, 'properties': filtered_props}
    _all_parent_rels_raw = get_parent_relationships(merged_def, schema)
    one_to_one_rels = get_one_to_one_rels(merged_def, schema)
    auto_create_oto_rels = [r for r in one_to_one_rels if not r['is_selector']]
    selector_oto_rels    = [r for r in one_to_one_rels if r['is_selector']]
    oto_prop_names = {r['prop_name'] for r in one_to_one_rels}

    # Direct-attachment FK rels (cmd_788/subtask_780a): `x-relationship:
    # { target: attachment, type: direct }` fields. Deliberately NOT folded
    # into parent_rels_raw/one_to_one_rels — see
    # get_direct_attachment_fk_props()'s docstring for why keeping it a
    # separate list is what excludes it from every autocomplete-specific
    # code path for free.
    direct_attachment_rels = get_direct_attachment_fk_props(merged_def)

    # Bridge rows this entity owns: x-bridge bridges (helpers/bridge_direction.py)
    # and the built-in ones (commentable, approvable, attachable), referenced via
    # a one-to-one_bridge x-relationship directly on fields.
    _bridge_cleanup_targets = bridge_names(schema) | {
        r['target'] for r in auto_create_oto_rels
        if r.get('relation_type') == 'one-to-one_bridge'
    }

    # Bridge cleanup relations: FK-on-parent bridge relations auto-created by this entity.
    # Parent delete must explicitly delete these bridge rows; onDelete: Cascade only flows
    # bridge → child (not parent → bridge).
    bridge_cleanup_rels = [
        {
            'relation_name': r['relation_name'],
            'prop_name': r['prop_name'],
            'target': r['target'],
        }
        for r in auto_create_oto_rels
        if r['target'] in _bridge_cleanup_targets
    ]
    # Pre-computed strings for service delete template
    if bridge_cleanup_rels:
        _bc_select = ', '.join(f'{r["prop_name"]}: true' for r in bridge_cleanup_rels)
        bridge_pre_delete_select = f'{{ {_bc_select} }}'
        bridge_post_delete_cleanups = '\n'.join(
            f'  await prisma.{r["target"]}.deleteMany({{ where: {{ id: {{ in: _bridgeRows'
            f'.map((r) => r.{r["prop_name"]}).filter(Boolean) }} }} }});'
            for r in bridge_cleanup_rels
        )
    else:
        bridge_pre_delete_select = None
        bridge_post_delete_cleanups = ''
    # Deleting an owner deletes its `attachable` bridge row; the database then only unlinks the
    # attachments (onDelete: SetNull). The delete service removes them first (rows in the same
    # transaction, stored files after commit) -- see lib/attachment/owner_cleanup.ts.
    bridge_attachment_cleanup_props = [r['prop_name'] for r in bridge_cleanup_rels if r['target'] == 'attachable']
    bridge_attachment_cleanup = bool(bridge_attachment_cleanup_props)
    if bridge_attachment_cleanup:
        bridge_post_delete_cleanups = '\n'.join(
            f'    _removedAttachmentKeys.push(...(await deleteBridgeAttachments(tx, _bridgeRows'
            f'.map((r) => r.{prop}))));'
            for prop in bridge_attachment_cleanup_props
        ) + '\n' + bridge_post_delete_cleanups

    parent_rels_raw = [r for r in _all_parent_rels_raw if r['prop_name'] not in oto_prop_names]
    # relationship_targets: deduplicated by target for import / type purposes
    seen: dict[str, dict] = {}
    for r in parent_rels_raw:
        seen.setdefault(r['target'], r)
    relationship_targets = list(seen.values())

    # parent_rels: all rels with relation_name derived from prop_name directly
    parent_rels = [
        {
            **r,
            'relation_name': r['prop_name'].removesuffix('_id'),
        }
        for r in parent_rels_raw
    ]

    # issue #681: scanning `parent_rels` (OTO-excluded) instead of
    # `_all_parent_rels_raw` (unfiltered) here missed an organization FK
    # marked `x-relationship: {type: one-to-one}` entirely — has_org_rel came
    # back False, silently turning off org-isolation (should_filter_by_org)
    # for such an entity's generated route/service code, while
    # generators_test.py's OWN has_org_rel (built from unfiltered
    # get_parent_relationships(), generators_test.py:4492/4550) still saw the
    # organization FK and kept generating the G3 cross-org-isolation Cypress
    # spec expecting 404s — a real generated-test-vs-generated-runtime
    # mismatch (spec asserts an isolation the route no longer enforces), not
    # a fixture artifact. A one-to-one FK to organization is a *stricter*
    # form of belonging to an organization than many-to-one, so it must
    # count for org-scoping exactly like a many-to-one one does; scanning the
    # unfiltered list (same source generators_test.py and generate.py's own
    # search-context `has_organization_id` already use) makes all three
    # agree. See TestOrgRelHonorsOneToOneSelector in
    # code_generator/tests/test_build_context.py for the regression coverage.
    has_org_rel          = any(r['target'] == 'organization' for r in _all_parent_rels_raw)
    should_filter_by_org = has_org_rel and model not in ('organization', 'user')
    # cmd_611/612: an org-scoped model whose organization relation is itself
    # OPTIONAL (organization_id nullable) needs its read-scope filter to admit
    # NULL rows too — `organization_id: { in: [...] }` never matches NULL in
    # SQL, so without this an org-less row is invisible to every org-scoped
    # actor, including its own creator, the moment organization stops being
    # required. Harmless no-op for a required-org model: organization_id is
    # never null there, so the extra OR branch never actually fires.
    org_relationship_optional = should_filter_by_org and not next(
        (r['required'] for r in _all_parent_rels_raw if r['target'] == 'organization'), True
    )

    # is_self_only / self_only_admin_bypass: entity-level access invariant
    # ("only the record's creator can access it") that no permission setting
    # can widen. Declared on the base entity (`x-self-only`) — see
    # get_self_only_flags() for the shorthand-vs-dict resolution rule.
    # Combines with should_filter_by_org via AND (both an org and a creator
    # scope may apply to the same entity) — never OR.
    #
    # Checked at TWO levels, not just model_def: for most entities def_key's
    # own definition IS model_def (or model_def is that entity's exclusive
    # raw '__'-prefixed twin), so either lookup finds the same declaration.
    # But a pass-through proxy view (`setting`, whose allOf resolves to the
    # *shared* `__user` raw entity also backing the real `user` entity) is
    # never merged into model_def — it keeps its own x-self-only declaration
    # on its own view-level dict (schema['definitions']['setting']).
    # Reading model_def alone would either miss it entirely, or — far worse
    # — if ever declared on the shared raw entity instead, leak the
    # restriction onto `user` too. Checking the def_key-level dict first
    # keeps `x-self-only: true` on `setting` scoped to `setting` alone.
    is_self_only, self_only_admin_bypass = get_self_only_flags(schema['definitions'].get(def_key, {}))
    if not is_self_only:
        is_self_only, self_only_admin_bypass = get_self_only_flags(model_def)

    # x-filter-values: entity-level access invariant restricting which rows
    # a view may see to those matching { field: [allowed values, ...] },
    # AND across fields, IN across each field's values (cmd_874/subtask_874f,
    # ruling_B Option A). Composes with should_filter_by_org / is_self_only
    # via AND (never OR) — see build{Entity}AccessWhere() in
    # getters.ts.jinja2, which ANDs this into the same `and` array as the
    # org-isolation and self-only clauses.
    #
    # Read from the VIEW entity itself (schema['definitions'][def_key]),
    # single-level like x-readonly-fields — x-filter-values lives in
    # _VIEW_LEVEL_CONFIG_KEYS (build_user_schema.py) and is never copied
    # onto the shared raw entity, so there is no raw-entity fallback to
    # check (unlike is_self_only's two-level read above, which exists only
    # because x-self-only IS copied to the raw entity for non-proxy models).
    _filter_values_raw: dict = _view_entry.get('x-filter-values') or {}
    _unresolved_filter_fields = sorted(set(_filter_values_raw) - set(filtered_props))
    if _unresolved_filter_fields:
        raise ValueError(
            f"x-filter-values on '{model}' references unknown propert"
            f"{'y' if len(_unresolved_filter_fields) == 1 else 'ies'}: "
            f"{_unresolved_filter_fields}. Each key must be an exact "
            "property name."
        )
    filter_values: dict[str, list] = {
        field: list(values) for field, values in _filter_values_raw.items()
    }
    # Select clause to re-fetch a pre-image row's filter_values fields at the
    # actual write (service.ts update<Entity>), mirroring is_self_only's own
    # _selfOnlyExisting pre-check — see that block for why this must be a
    # PRE-image read (before the transaction), not the post-write value.
    filter_values_select: str | None = (
        '{ ' + ', '.join(f'{f}: true' for f in filter_values) + ' }'
        if filter_values else None
    )

    # x-import-key: natural key fields (CSV export column guarantee, Phase 1;
    # natural-key import matching, Phase 2). Dotted FK paths (e.g. role.name)
    # are Phase 2-only — Phase 1 export only needs the non-dotted portion.
    _import_key_raw = model_def.get('x-import-key') or []
    import_key_fields = [f for f in _import_key_raw if '.' not in f]
    has_import_key = bool(_import_key_raw)

    # x_relationships_list: m2o/o2o FK relations, used by the CSV export
    # getter to flatten FK id -> display value. Every relation is included
    # regardless of labelField shape (cmd_382, decided 2026-07-19,
    # postdating and superseding cmd_351's 2026-07-17 exclusion guard — see
    # cmd_432 merge report for the cross-branch history check): a composite
    # (list) or dotted-path labelField previously caused the FK column to be
    # silently dropped from CSV export entirely — it's excluded from
    # export_scalar_fields (FK columns aren't scalars) AND was excluded here,
    # so the column vanished with no error (real-world case: proj_c
    # inventory_movement's from_inventory_id/to_inventory_id, whose target
    # labelField is a composite [product.name, location.name, lot_number,
    # expiration_date]). Each path segment is resolved via the same helper
    # used elsewhere for labels (build_label_expression) and joined into one
    # display string; the nested Prisma include it needs is already present
    # in include_props_list (built below via the identical helper).
    #
    # display_col naming (DP-2, cmd_394 §5, Option D): when the target's
    # labelField is a simple (non-dotted) string, display_col names the
    # actual labelField rather than always assuming "_name" — the two
    # column-naming systems (export display_col vs. import csv_col, see
    # import_key_specs below) must agree, or a dotted x-import-key can never
    # find its column in the exported CSV (MISSING_COLUMN). Composite/dotted
    # labelFields (no single field name to name the column after) fall back
    # to the "_name" suffix — those are not expected to serve as dotted
    # x-import-key sources.
    from helpers.label_field import build_label_expression as _xrl_build_label_expression

    def _xrl_build(_item_var: str, _label_field, _target: str) -> dict:
        try:
            return _xrl_build_label_expression(_item_var, _label_field, _target, schema)
        except ValueError:
            # Malformed/unresolvable labelField path — never silently drop the
            # column (that's the exact failure mode this fix exists for). Fall
            # back to the target's own display-fallback chain; 'id' always
            # exists, so this second attempt cannot itself raise.
            _xrl_tprops = _raw_def(_target, schema).get('properties') or {}
            _xrl_fallback = next((f for f in ('name', 'title', 'label', 'id') if f in _xrl_tprops), 'id')
            return _xrl_build_label_expression(_item_var, _xrl_fallback, _target, schema)

    x_relationships_list = []
    export_uses_format_label_value = False
    for r in parent_rels:
        _xrl_simple_label = (
            r['label_field'] if isinstance(r['label_field'], str) and '.' not in r['label_field'] else None
        )
        _xrl_built = _xrl_build(f"row.{r['relation_name']}", r['label_field'], r['target'])
        if _xrl_built['has_format']:
            export_uses_format_label_value = True
        # cmd_548: composite/dotted labelFields also need a candidate-rooted
        # ('c') variant of the SAME expression for import-side label
        # matching — the import map is built from `prisma.<target>.findMany()`
        # results directly, not nested under a parent row, so the root
        # variable must differ. This is the SAME helper call with the SAME
        # label_field/target/schema/join_separator inputs as the export
        # expression above (only item_var differs) — export and import can
        # never render the label text differently for the same values, since
        # both are one call away from identical inputs.
        _xrl_import_built = (
            _xrl_build('c', r['label_field'], r['target']) if _xrl_simple_label is None else None
        )
        x_relationships_list.append({
            'field': r['relation_name'],
            'display_col': (
                f"{r['relation_name']}_{_xrl_simple_label}" if _xrl_simple_label
                else f"{r['relation_name']}_name"
            ),
            'label_expr': _xrl_built['expression'],
            # cmd_530: needed to build import_fk_specs below — a relation is
            # only import-resolvable-by-scalar-field when its labelField is a
            # single field (simple_label is None for composite/dotted
            # labelFields). cmd_548: composite/dotted labelFields are still
            # import-resolvable via full-label-text matching — see
            # import_label_expr/prisma_include below.
            'prop_name': r['prop_name'],
            'target': r['target'],
            'simple_label': _xrl_simple_label,
            'import_label_expr': _xrl_import_built['expression'] if _xrl_import_built else None,
            # cmd_621: import_label_expr can itself invoke formatLabelValue
            # (same helper/inputs as the export label_expr — see cmd_548 note
            # above) — the import route must import it iff this is true for
            # at least one composite/dotted labelField relation. Tracked
            # separately from export_uses_format_label_value because the
            # export and import code paths render in different template
            # files (page_list/form_view/etc. vs. api_import_route) and each
            # must only import what it actually calls.
            'import_has_format': _xrl_import_built['has_format'] if _xrl_import_built else False,
            'prisma_include': _xrl_import_built['prisma_include'] if _xrl_import_built else None,
        })

    # export_scalar_fields: explicit allowlist of CSV export columns (cmd_324 V1).
    # Replaces the former exclusion-list ('...rest' spread) design, which leaked
    # any new scalar column (including sensitive ones) by default. The allowlist
    # is derived from the same view-visible field set used elsewhere in this
    # function (x-generate.fields, falling back to all base-model properties),
    # restricted to actual scalar columns on the base model.
    _SYSTEM_FIELDS = {
        'id', 'created_at', 'updated_at', 'creator_id', 'updater_id',
        'organization_id', 'tenant_id',
    }
    # cmd_420: parent_rels_raw alone misses FKs to internal bridge models
    # (approvable_id, inventory_transactionable_id, ...) — see
    # get_internal_bridge_fk_prop_names() docstring for why.
    _fk_prop_names = {r['prop_name'] for r in parent_rels_raw} | get_internal_bridge_fk_prop_names(model_def, schema)
    # Order source: x-display.form (if declared) takes the declared order,
    # followed by any remaining scalar properties in schema order (x-display.form
    # may deliberately omit rarely-edited fields from the form without meaning
    # to drop them from CSV export too). Without x-display.form, plain schema
    # declaration order applies. x-generate.fields no longer doubles as an
    # order source here — cmd_568: it is filter-only, so a declared fields
    # allowlist can no longer silently reorder CSV export columns relative
    # to the form/view display order.
    _form_order = (model_def.get('x-display') or {}).get('form')
    if _form_order:
        _export_order_source = list(_form_order) + [
            k for k in model_def.get('properties', {}) if k not in _form_order
        ]
    else:
        _export_order_source = list(model_def.get('properties', {}).keys())
    _export_allowlist = set(gen_cfg['fields']) if gen_cfg.get('fields') else None

    def _is_export_scalar(_prop: dict) -> bool:
        _ptype = _prop.get('type')
        if isinstance(_ptype, list):  # nullable scalar, e.g. ['string', 'null']
            return True
        return _ptype in ('string', 'integer', 'number', 'boolean')

    export_scalar_fields = [
        f for f in _export_order_source
        if f not in _SYSTEM_FIELDS
        and f not in _fk_prop_names
        and f not in write_only_field_names  # cmd_801: credential material, never exported
        and f in model_def.get('properties', {})
        and _is_export_scalar(model_def['properties'][f])
        and (_export_allowlist is None or f in _export_allowlist)
    ]

    # DP-1 (cmd_394 §3, Option B — conservative UNION): non-dotted x-import-key
    # scalars are unioned into export_scalar_fields, but ONLY when already
    # present in the view-visible allowlist (x-generate.fields, or all
    # properties when unrestricted). A key hidden from the view (e.g. a
    # candidate future user.email import key, SA-1 pending) is NEVER unioned
    # in — the cmd_321/324 security ruling (DQ-1=A, view-visible wins) takes
    # precedence over roundtrip convenience. Dotted FK keys are handled
    # separately by x_relationships_list/DP-2 above.
    _view_visible_fields = set(gen_cfg.get('fields') or model_def.get('properties', {}).keys())
    for _f in import_key_fields:
        if _f not in export_scalar_fields and _f in _view_visible_fields:
            export_scalar_fields.append(_f)

    # export_import_key_fields: the subset of import_key_fields that made it
    # into export_scalar_fields (now including the DP-1 UNION above) — this
    # drives the N4 test's assertion list so it only asserts what the
    # allowlist actually guarantees (a key hidden from the view, per DQ-1=A,
    # is still absent from export and thus absent here).
    export_import_key_fields = [f for f in import_key_fields if f in export_scalar_fields]

    # ────────────────────────────────────────────────────────────────
    # Import eligibility — SINGLE PLACE (deliberately left open in cmd_328; cmd_330 adds import: flag).
    # Rule: primary entity AND x-import-key AND import:true AND (new:true OR edit:true).
    # import:false suppresses (a) own import route/UI/test only.
    # (b) dotted-FK lookups by other entities are unaffected —
    #     import_key_specs is built unconditionally below regardless of this flag.
    # ────────────────────────────────────────────────────────────────
    # Import eligibility requires the entity to be a primary entity (not an alias/view).
    # e.g., 'setting' (parent) maps to 'user' (model) — only 'user' should be import-eligible.
    # This satisfies the cmd_328 guidance: "having x-import-key must not be hardcoded to imply import-eligible".
    _is_primary_entity = (parent == model)
    _import_flag       = gen_cfg.get('import', True)          # x-generate.import (cmd_330)
    import_eligible    = (
        _is_primary_entity and has_import_key and _import_flag and (can_create or can_update)
    )
    import_can_create  = import_eligible and can_create   # Tier1: x-generate.new
    import_can_update  = import_eligible and can_update   # Tier1: x-generate.edit

    # import_key_specs: structured key info for api_import_route.ts template.
    # Batch2: is_dotted=True (dotted FK, e.g. role.name) implemented — fk_nullable
    # drives whether an empty CSV value resolves to FK=null or NOT_FOUND.
    import_key_specs = []
    for _raw in _import_key_raw:
        if '.' in _raw:
            _fk_entity, _fk_field = _raw.split('.', 1)
            # Determine if the FK column on the parent model is nullable.
            _fk_col      = f'{_fk_entity}_id'
            _fk_prop     = model_def.get('properties', {}).get(_fk_col, {})
            _fk_types    = _fk_prop.get('type', [])
            if isinstance(_fk_types, str):
                _fk_types = [_fk_types]
            _fk_nullable = 'null' in _fk_types
            # DP-2a (cmd_394 §12): the Prisma model to query is the FK's
            # x-relationship.target, NOT the dotted-key property prefix —
            # they diverge whenever the relation uses an aliased FK name
            # (e.g. approver_role_id targets model 'role', not 'approver_role').
            # Falls back to the prefix when x-relationship/target is absent
            # (keeps prior behavior for any not-yet-annotated schema).
            _lookup_entity = _fk_prop.get('x-relationship', {}).get('target', _fk_entity)
            # cmd_521: same discriminant as should_filter_by_org (cmd_515) —
            # applied to the dotted FK's LOOKUP entity rather than the parent
            # model. A lookup entity without organization_id is system-global
            # (e.g. 'role'); filtering it would break every dotted lookup
            # against it (all rows are legitimately visible org-wide).
            _lookup_entity_def = (
                schema['definitions'].get(f'__{_lookup_entity}', {})
                or schema['definitions'].get(_lookup_entity, {})
            )
            _lookup_has_org = 'organization_id' in _lookup_entity_def.get('properties', {})
            _lookup_entity_filter_by_org = _lookup_has_org and _lookup_entity not in ('organization', 'user')
            # cmd_611/612: the org/user exclusion above is correct (neither
            # model has its own organization_id to filter on), but when the
            # lookup target IS 'organization' itself, that leaves the
            # candidate search entirely unfiltered — a CSV row naming ANY
            # organization in the system (not just one the actor belongs
            # to) resolves and gets attached. Filter organization candidates
            # by their OWN id being in the actor's associated-org list
            # instead of by an organization_id column that doesn't exist
            # on this model.
            _lookup_entity_filter_by_self_id = _lookup_entity == 'organization'
            # cmd_964 (Issue #88): same reasoning as `org_relationship_optional`
            # above, but for the LOOKUP entity's own organization_id, not the
            # importing entity's. `organization_id: { in: _importOrgIds } }`
            # never matches NULL in SQL, so a lookup entity whose own org
            # relation is optional (e.g. a supplier/item shared org-wide)
            # silently fails to resolve any org-less row — the import can
            # never re-find a record the export itself just emitted.
            _lookup_org_relationship_optional = _lookup_entity_filter_by_org and _is_nullable(
                _lookup_entity_def.get('properties', {}).get('organization_id', {})
            )
            import_key_specs.append({
                'raw':                  _raw,
                'is_dotted':            True,
                'csv_col':              f'{_fk_entity}_{_fk_field}',   # e.g. 'role_name'
                'var_prefix':           _fk_entity,                     # e.g. 'approver_role' — unique per key; drives generated var/error-message naming so two dotted keys resolving to the same lookup_entity (e.g. approver_role.name + requestor_role.name, both target 'role') don't collide on the same TS const name
                'lookup_entity':        _lookup_entity,                 # e.g. 'role' — actual Prisma model name (x-relationship.target)
                'lookup_entity_pascal': to_pascal_case(_lookup_entity),  # e.g. 'Role'
                'lookup_field':         _fk_field,                      # e.g. 'name'
                'result_col':           _fk_col,                        # e.g. 'role_id'
                'fk_nullable':          _fk_nullable,
                'lookup_entity_filter_by_org': _lookup_entity_filter_by_org,
                'lookup_entity_filter_by_self_id': _lookup_entity_filter_by_self_id,
                'lookup_entity_org_relationship_optional': _lookup_org_relationship_optional,
            })
        else:
            # Issue #525: a non-dotted (plain scalar) key column must
            # resolve nullable the same way import_field_specs already
            # does for this same column (below, `_nullable = 'null' in
            # _types`) — this was previously hardcoded False, so an
            # optional key column's empty CSV cell never matched an
            # existing NULL (or legacy '') row, producing spurious
            # duplicate rows on re-import. Reuses the 'fk_nullable' key
            # name for symmetry with the dotted branch above, even though
            # this column isn't an FK — the template already branches on
            # `spec.fk_nullable` regardless of is_dotted.
            _key_nullable = _is_nullable(model_def.get('properties', {}).get(_raw, {}))
            import_key_specs.append({
                'raw':           _raw,
                'is_dotted':     False,
                'csv_col':       _raw,
                'lookup_entity': None,
                'lookup_field':  _raw,
                'result_col':    _raw,
                'fk_nullable':   _key_nullable,
                'lookup_entity_filter_by_org': False,
                'lookup_entity_filter_by_self_id': False,
                'lookup_entity_org_relationship_optional': False,
            })

    # import_fk_specs (cmd_530): generalizes the dotted-FK lookup-by-label
    # mechanism above from "x-import-key FKs only" to "every screen-editable
    # FK relation" — closing the gap where a FK that's editable on the
    # screen (present in x_relationships_list, i.e. in filtered_props) but
    # NOT declared in x-import-key had zero CSV-import write path (silently
    # dropped on both CREATE and UPDATE — the reported bug, root cause 筋2).
    # Also fixes 筋1 (a *declared* dotted key FK was never written on UPDATE,
    # only merged into CREATE data via keyWhere) by routing every entry here
    # — key or not — into updateData in the template.
    #
    # cmd_548: composite/dotted labelFields (x_relationships_list['simple_label']
    # is None) used to be excluded here entirely — there's no single lookup
    # field to resolve a CSV cell back to. They're now import-resolvable via
    # full-label-text matching (is_composite=True; see
    # option_ko_label_match design): the pre-built
    # label→id map (import_label_expr/prisma_include, computed above with
    # the same helper/inputs as the export label_expr) is matched against
    # the whole CSV cell instead of a single scalar field. Non-editable
    # (x-readonly) FKs are still excluded — they have no business being
    # writable via import just because they're visible in export. Both
    # exclusion classes remain exported but become import_unimportable_columns
    # below (fail loud instead of silent drop).
    def _fk_nullable_and_org_filter(_prop_name: str, _lookup_entity: str) -> tuple[bool, bool, bool, bool]:
        _fk_prop  = model_def.get('properties', {}).get(_prop_name, {})
        _fk_types = _fk_prop.get('type', [])
        if isinstance(_fk_types, str):
            _fk_types = [_fk_types]
        _fk_nullable = 'null' in _fk_types
        _lookup_entity_def = (
            schema['definitions'].get(f'__{_lookup_entity}', {})
            or schema['definitions'].get(_lookup_entity, {})
        )
        _lookup_has_org = 'organization_id' in _lookup_entity_def.get('properties', {})
        _lookup_entity_filter_by_org = _lookup_has_org and _lookup_entity not in ('organization', 'user')
        # cmd_611/612: see the matching comment in the dotted x-import-key
        # block above — 'organization' as a lookup target needs a self-id
        # filter, not an organization_id filter (it has no such column).
        _lookup_entity_filter_by_self_id = _lookup_entity == 'organization'
        # cmd_964 (Issue #88): see the matching comment in the dotted
        # x-import-key block above — a lookup entity whose own organization_id
        # is optional needs the OR-null form, or an org-less row is never
        # re-found on import.
        _lookup_org_relationship_optional = _lookup_entity_filter_by_org and _is_nullable(
            _lookup_entity_def.get('properties', {}).get('organization_id', {})
        )
        return _fk_nullable, _lookup_entity_filter_by_org, _lookup_entity_filter_by_self_id, _lookup_org_relationship_optional

    _key_relation_names = {s['var_prefix'] for s in import_key_specs if s['is_dotted']}
    import_fk_specs = [
        {**s, 'is_key': True, 'is_composite': False} for s in import_key_specs if s['is_dotted']
    ]
    for r in x_relationships_list:
        if r['field'] in _key_relation_names:
            continue
        if r['prop_name'] in readonly_fields:
            continue
        _lookup_entity = r['target']
        _fk_nullable, _lookup_entity_filter_by_org, _lookup_entity_filter_by_self_id, _lookup_org_relationship_optional = (
            _fk_nullable_and_org_filter(r['prop_name'], _lookup_entity)
        )
        if r['simple_label'] is None:
            import_fk_specs.append({
                'raw':                  r['field'],
                'is_dotted':            False,
                'is_composite':         True,
                'csv_col':              r['display_col'],
                'var_prefix':           r['field'],
                'lookup_entity':        _lookup_entity,
                'lookup_entity_pascal': to_pascal_case(_lookup_entity),
                'result_col':           r['prop_name'],
                'fk_nullable':          _fk_nullable,
                'lookup_entity_filter_by_org': _lookup_entity_filter_by_org,
                'lookup_entity_filter_by_self_id': _lookup_entity_filter_by_self_id,
                'lookup_entity_org_relationship_optional': _lookup_org_relationship_optional,
                'is_key':               False,
                'import_label_expr':    r['import_label_expr'],
                'has_format':           r['import_has_format'],
                'prisma_include':       r['prisma_include'],
            })
            continue
        import_fk_specs.append({
            'raw':                  f"{r['field']}.{r['simple_label']}",
            'is_dotted':            True,
            'is_composite':         False,
            'csv_col':              r['display_col'],
            'var_prefix':           r['field'],
            'lookup_entity':        _lookup_entity,
            'lookup_entity_pascal': to_pascal_case(_lookup_entity),
            'lookup_field':         r['simple_label'],
            'result_col':           r['prop_name'],
            'fk_nullable':          _fk_nullable,
            'lookup_entity_filter_by_org': _lookup_entity_filter_by_org,
            'lookup_entity_filter_by_self_id': _lookup_entity_filter_by_self_id,
            'lookup_entity_org_relationship_optional': _lookup_org_relationship_optional,
            'is_key':               False,
        })

    # cmd_521 + cmd_530: whether ANY dotted-FK lookup in this route needs the
    # actor's org id list — drives the import/computation gates in
    # api_import_route.ts.jinja2 (they must fire even when the parent
    # model itself is not should_filter_by_org, e.g. a system-global
    # parent with a dotted FK into an org-scoped lookup entity). Computed
    # from import_fk_specs (superset of import_key_specs' dotted entries)
    # so newly-importable non-key FKs pull the org-scoped lookup gate in too.
    # cmd_611/612: also fires for lookup_entity_filter_by_self_id (the
    # 'organization' lookup-target case) — that filter needs the same
    # _importOrgIds list, just applied to the candidate's own id instead of
    # an organization_id column.
    any_dotted_fk_needs_org_filter = any(
        s['lookup_entity_filter_by_org'] or s['lookup_entity_filter_by_self_id']
        for s in import_fk_specs
    )

    # cmd_621: whether ANY composite-labelField import_label_expr in this
    # route calls formatLabelValue — drives the conditional import in
    # api_import_route.ts.jinja2. cmd_607 removed the unconditional import as
    # dead-binding lint debt; that was correct for THAT template snapshot,
    # but import_label_expr renders {{ }}-injected calls the jinja2 source
    # text never spells out, so a static read of the template can't see this
    # dependency — only s.get('has_format') (only composite-branch specs
    # carry it) can.
    import_uses_format_label_value = any(s.get('has_format') for s in import_fk_specs)

    # import_unimportable_columns (cmd_530): exported FK display columns with
    # no CSV-import write path (composite/dotted labelField, or read-only on
    # screen) — a CSV column the generated route would otherwise silently
    # accept and discard. Checked against the CSV header at request time so
    # the route refuses (fail loud) rather than answering "success" while
    # dropping the column — see the fail-loud requirement 筋2 fix companion.
    _import_fk_csv_cols = {s['csv_col'] for s in import_fk_specs}
    import_unimportable_columns = [
        rel['display_col'] for rel in x_relationships_list
        if rel['display_col'] not in _import_fk_csv_cols
    ]
    # x-self-only: creator_id is exported (read-only, for diagnostics — see
    # export_scalar_fields below) but must never be settable from a CSV. A
    # CSV header naming it is a hard reject, not a silently-ignored column,
    # matching the "import cannot do more than the screen" invariant —
    # creator_id is never screen-editable either.
    if is_self_only:
        import_unimportable_columns = import_unimportable_columns + ['creator_id']

    # _create_feasible: True if all required non-system fields can be provided via CSV.
    # Required fields that are NOT in export_scalar_fields and NOT resolvable via
    # import_key_specs (i.e., not a dotted-FK target) cannot be supplied on CREATE
    # (e.g., approval_flow.approver_role_id is a required FK outside export_scalar_fields
    # → CREATE would throw a Prisma "missing required argument" error → 500).
    #
    # DP-1b/1c (cmd_394 §10-11, decided): only writes whose VALUE SOURCE is
    # visible in the exported CSV may count toward CREATE feasibility.
    #   Type 1 — direct scalar key (e.g. entity_name): already covered by
    #            `- set(export_scalar_fields)` below (DP-1a guarantees visibility).
    #   Type 2 — dotted-FK result_col (e.g. role_id, from role.name): the FK id
    #            itself is never exported, but its VALUE SOURCE is the exported
    #            display column (role_name) — permitted.
    #   Forbidden — a dotted-FK key whose csv_col is NOT an exported display
    #            column (invisible source). validate.py's E_IMPORT_KEY_INVISIBLE
    #            gate (DP-1a) rejects such schemas outright; this guards
    #            defense-in-depth for contexts that bypass that gate (e.g. tests).
    #
    # cmd_609: a required FK to an internal bridge model (e.g. approvable_id,
    # x-relationship.type == 'one-to-one_bridge') is server-managed plumbing —
    # the service layer creates and wires it at CREATE time, it is never a
    # column a client is expected to fill via CSV. Before this fix, such a
    # field fell through as an unfillable required gap (it is excluded from
    # export_scalar_fields precisely because it's internal, but nothing then
    # removed it from the gap set), so _create_feasible was False even though
    # CREATE is genuinely fine. That false negative combines with edit:false
    # (import_can_update also False) to collapse the entire import route to
    # the ENTITY_IMPORT_NOT_SUPPORTED 400 stub (api_import_route.ts.jinja2:24)
    # for any x-approval entity that also disallows edit. Reuse the same
    # get_internal_bridge_fk_prop_names() helper validate.py:326 and
    # generators_test.py:3551 already call — do not hand-maintain a parallel
    # name list here, or this exact class of gap recurs a third time.
    _SYSTEM_AND_AUTO_IDS = {
        'id', 'created_at', 'updated_at', 'creator_id', 'updater_id',
        'organization_id', 'tenant_id',
    }
    _internal_bridge_fk_names = get_internal_bridge_fk_prop_names(model_def, schema)
    _fk_display_col_names = {rel['display_col'] for rel in x_relationships_list}
    _import_resolvable_cols = {
        spec['result_col'] for spec in import_fk_specs
        if spec['csv_col'] in _fk_display_col_names
    }
    _required_by_schema     = set(model_def.get('required', []))
    _create_required_gaps   = (
        _required_by_schema
        - _SYSTEM_AND_AUTO_IDS
        - _internal_bridge_fk_names
        - set(export_scalar_fields)
        - _import_resolvable_cols
    )
    _create_feasible = len(_create_required_gaps) == 0

    # Revise import_can_create with the feasibility gate — Tier1.
    import_can_create = import_eligible and can_create and _create_feasible

    # import_update_fields: CSV columns applied on UPDATE (key columns excluded).
    # On CREATE: use export_scalar_fields (all columns).
    # On UPDATE: key columns identify the row; don't overwrite them.
    import_update_fields = [f for f in export_scalar_fields if f not in import_key_fields]

    # import_field_specs: per-column type info for coercion in template.
    _TSTYPE_MAP = {'string': 'string', 'integer': 'number', 'number': 'number', 'boolean': 'boolean'}
    import_field_specs = []
    for _f in export_scalar_fields:
        _prop  = model_def.get('properties', {}).get(_f, {})
        _types = _prop.get('type', ['string'])
        if isinstance(_types, str):
            _types = [_types]
        _nullable  = 'null' in _types
        _base      = [t for t in _types if t != 'null']
        if _prop.get('_prisma_decimal_type'):
            # Decimal is exposed as JSON type "string" (precision-preserving),
            # but must not go through the generic 'string' passthrough
            # without at least a numeric-format check -- a CSV cell like
            # "abc" would otherwise reach `tx.model.create()` unvalidated and
            # surface as an opaque Prisma write error instead of an
            # INVALID_VALUE row error. 'decimal' still returns the raw string
            # (never Number()) so precision is never at risk either way.
            _ts_type = 'decimal'
        else:
            _ts_type = _TSTYPE_MAP.get(_base[0] if _base else 'string', 'string')
        import_field_specs.append({
            'name':      _f,
            'ts_type':   _ts_type,
            'nullable':  _nullable,
            'is_key':    _f in import_key_fields,
            'is_update': _f not in import_key_fields,
            # Issue #1273: the same server-side length limit as service_validation.ts.
            'max_length': string_max_length(_prop) if _ts_type == 'string' and is_length_checked_string(_prop) else None,
        })

    has_assignee_id   = 'assignee_id' in filtered_props
    # cmd_874/subtask_874f: filter_values fields are appended so the write
    # paths that already fetch a pre-image row via item_context_select
    # (api_detail_route.ts, api_bulk_route.ts) can pre-image-check
    # x-filter-values without an extra query.
    _filter_value_select_fields = ''.join(f', {f}: true' for f in sorted(filter_values))
    item_context_select = (
        f'{{ id: true, creator_id: true'
        f'{", assignee_id: true" if has_assignee_id else ""}'
        f'{_filter_value_select_fields} }}'
    )

    # is_audited: when true, generated service.ts wraps create/update/delete
    # with calls to recordAuditEvent so role/permission changes (and any other
    # entity flagged via `x-audit: true` on its `_detail`) leave a row in
    # `audit_log`. Drive this from `x-audit` on the `_detail` definition so
    # adding a new protected entity is a schema-only change. Fallback to the
    # base entity for symmetry with x-generate/x-display.
    _detail_for_audit = schema['definitions'].get(def_key, {}) or {}
    _base_for_audit = _raw_def(model, schema)
    is_audited = bool(
        _detail_for_audit.get('x-audit') is True
        or _base_for_audit.get('x-audit') is True
    )

    # Scalar columns the paginated API/page-list will accept for sort/filter.
    # Always include audit columns. Anything not in this set is silently ignored
    # at request time so external input cannot pick arbitrary Prisma columns.
    _scalar_props = [
        k for k, v in filtered_props.items()
        if _is_scalar_prop(v) and k not in write_only_field_names  # cmd_801: no sort/filter oracle on credential material
    ]
    for _extra in ('id', 'created_at', 'updated_at', 'creator_id'):
        if _extra not in _scalar_props:
            _scalar_props.append(_extra)
    if has_assignee_id and 'assignee_id' not in _scalar_props:
        _scalar_props.append('assignee_id')
    # Issue #901: only a column the database can search through an index is
    # sortable/filterable -- in the REST allow-list and therefore in every
    # panel built from it (Web, mobile, dashboard filters, OpenAPI). See
    # _searchable_columns().
    _all_scalar_props = list(_scalar_props)
    _scalar_props = _searchable_columns(model, _scalar_props, filtered_props)
    sort_filter_unindexed_fields = [c for c in _all_scalar_props if c not in _scalar_props]
    # Index-exempt (enum / boolean) columns searched without an index: the list
    # query runs under a statement timeout when a request filters or sorts by
    # one (getters_internal.ts.jinja2, UNINDEXED_SEARCH_FIELDS).
    _indexed_here = _prisma_indexed_columns(model)
    unindexed_search_fields = [c for c in _scalar_props if _indexed_here is not None and c not in _indexed_here]
    unindexed_search_fields_quoted = ', '.join(f"'{c}'" for c in unindexed_search_fields)
    sortable_fields_quoted = ', '.join(f"'{c}'" for c in _scalar_props)
    filterable_fields_quoted = sortable_fields_quoted

    # Per-column clause-shape kind for buildFilter/buildOrderBy (app-generator#753).
    # id/created_at/updated_at/creator_id/assignee_id may be injected into
    # _scalar_props above without a filtered_props entry -- .get({}) falls
    # through to 'string', which happens to be correct for id/creator_id/
    # assignee_id (string UUIDs) but wrong for created_at/updated_at
    # (DateTime), so those two are defaulted explicitly below.
    _field_kinds = {c: _column_filter_kind(filtered_props.get(c, {})) for c in _scalar_props}
    for _dc in ('created_at', 'updated_at'):
        if _dc in _field_kinds:
            _field_kinds[_dc] = 'date'
    field_kinds_quoted = ', '.join(f"'{c}': '{k}'" for c, k in _field_kinds.items())

    # Valid raw enum literal list per 'enum'-kind column (app-generator#756
    # Finding 3): buildFilter validates an incoming is/isAnyOf filter value
    # against this before building the Prisma clause, since a value that
    # isn't a real member of the enum type crashes rather than returning
    # zero rows. Same source list _column_filter_kind's caller already reads
    # for `entries` (generators.py's page_list_context) -- not re-derived,
    # just also exposed here since getters_ctx (this function's return dict)
    # is snapshotted before page_list_context ever runs (see build_context.py
    # relation_filter_fields_quoted's comment above for why this can't live
    # in generators.py instead).
    _enum_members = {
        c: filtered_props[c]['enum']
        for c in _scalar_props
        if _field_kinds.get(c) == 'enum' and isinstance(filtered_props.get(c, {}).get('enum'), list)
    }
    enum_members_quoted = ', '.join(
        f"'{c}': [{', '.join(chr(39) + str(v) + chr(39) for v in vals)}]"
        for c, vals in _enum_members.items()
    )

    # Decimal scale per 'decimal'-kind column (app-generator#756): the
    # GridColDef.type: 'number' filter control's native <input type="number">
    # round-trips a typed value through the browser's own IEEE-754 double
    # (e.g. '99.99' -> 99.98999999999999488...) before it ever reaches
    # buildFilter -- confirmed empirically via real Cypress UI interaction
    # (subtask_1193a), not a theoretical concern: this breaks exact-match
    # (and boundary comparison) filtering against a column whose stored
    # value is exact. buildFilter re-quantizes a JS-number-typed decimal
    # filter value with this scale (toFixed) before building the Prisma
    # clause, recovering the precision the browser's number input lost.
    # A REST caller's plain string value (parsePageOpts) is untouched --
    # only ever a problem for a value that arrived as a JS number.
    _decimal_scales = {
        c: filtered_props[c]['x-decimal-scale']
        for c in _scalar_props
        if _field_kinds.get(c) == 'decimal' and filtered_props.get(c, {}).get('x-decimal-scale') is not None
    }
    decimal_scales_quoted = ', '.join(f"'{c}': {s}" for c, s in _decimal_scales.items())

    # Text fields used by searchXxxOptions for substring matching. Auto-derived
    # human-readable string columns (shared with the pg_trgm full-text search
    # rule in generate.py:_derive_text_fields) so callers don't accidentally
    # search across freeform fields, FKs, enums, or write-only properties.
    searchable_text_fields = derive_text_fields(filtered_props)
    # Relation fields auto-derived from x-relationship.labelField (e.g.
    # inventory matching by product name) — rendered as a one-hop nested
    # Prisma `where` alongside the plain fields. Same source as the label
    # shown on screen and as cmd_548's CSV-import full-match, so the search
    # target can never drift from the display (cmd_552).
    searchable_relation_fields = derive_searchable_relation_fields(filtered_props, schema)
    # cmd_627: widen with fields other entities reference THROUGH one of
    # this entity's own relations via a composite/dotted labelField (e.g.
    # goods_receipt_line's inventory_id labelField includes `location.code`
    # — a plain one-hop field from inventory's own perspective, even though
    # it's a second hop relative to goods_receipt_line). See
    # derive_cross_entity_searchable_fields()'s docstring.
    for _rf in derive_cross_entity_searchable_fields(model, schema):
        if _rf not in searchable_relation_fields:
            searchable_relation_fields.append(_rf)
    # Integer columns that other entities' labelField shows as a plain segment
    # (e.g. step_no): matched by equality against an all-digit token, since
    # `contains` is string-only. See derive_searchable_integer_fields().
    searchable_integer_fields = [
        f for f in derive_searchable_integer_fields(model, schema) if f in filtered_props
    ]
    # x-version-of identity: its display columns live on the current version, which a
    # brand-new identity does not have yet, and a version's parent FK shows the identity
    # id. Match the row id too (an extra OR alternative; existing matches are unchanged).
    searchable_id = any(v['identity'] == model for v in version_of_entities(schema))
    searchable_fields_display = searchable_text_fields + [
        '.'.join(p for p in (rf['relation'], rf.get('via'), rf['field']) if p)
        for rf in searchable_relation_fields
    ] + searchable_integer_fields + (['id'] if searchable_id else [])
    # Default ordering for the search action — newest entities are the most
    # likely autocomplete picks. Falls back to id when no audit column exists.
    default_search_order_field = (
        'name' if 'name' in filtered_props
        else 'code' if 'code' in filtered_props
        else 'created_at' if 'created_at' in filtered_props
        else 'id'
    )
    default_search_order_dir = 'asc' if default_search_order_field in ('name', 'code') else 'desc'

    # Reverse one-to-one rels (FK is in the target, pointing back to this model)
    # e.g. pre_check.checkup_id → checkup; defined as plain $ref in the _detail extension
    reverse_oto_rels = get_detail_ref_rels(parent, merged_def, schema)

    # Flatten rels (x-outputType: flatten on non-array $ref properties in _detail)
    flatten_rels = get_flatten_rels(parent, merged_def, schema)
    # FK props in the parent model for m2o flatten rels — shown as accordion, not plain TextField
    flatten_m2o_fk_props = {f'{r["prop_name"]}_id' for r in flatten_rels if r['is_m2o']}

    # For m2o flatten rels with FK fields in their target: upgrade the simple 'rel: true' include
    # to 'rel: { include: { nested_rel: true } }' so the nested labels are fetchable in detail
    _flatten_m2o_nested: dict[str, str] = {}
    for _fr in flatten_rels:
        if not _fr['is_m2o']:
            continue
        _nested_fk = [f for f in _fr['fields'] if f.get('is_fk')]
        if _nested_fk:
            _parts = ', '.join(f"{f['relation_name']}: true" for f in _nested_fk)
            _flatten_m2o_nested[_fr['relation_name']] = f'{{ include: {{ {_parts} }} }}'

    # Non-m2o flatten rel include entries (FK is in target; add to detail query)
    flatten_non_m2o_include_entries: list[str] = []
    for _fr in flatten_rels:
        if _fr['is_m2o']:
            continue
        _nested_fk    = [f for f in _fr['fields'] if f.get('is_fk')]
        _nested_array = [f for f in _fr['fields'] if f.get('is_array')]
        _inner_parts: list[str] = []
        _inner_parts.extend(f"{f['relation_name']}: true" for f in _nested_fk)
        # Array fields (e.g., pre_check_detail.symptoms) need to be pulled
        # into the parent's detail query — otherwise the typed result
        # misses the field declared on the *_detail type and TS rejects
        # the return shape (see TypeError on
        # `Property 'symptoms' is missing in type … but required in
        # type { symptoms: Symptom[] }`).
        _inner_parts.extend(f"{f['name']}: true" for f in _nested_array)
        if _inner_parts:
            flatten_non_m2o_include_entries.append(
                f"{_fr['relation_name']}: {{ include: {{ {', '.join(_inner_parts)} }} }}"
            )
        else:
            flatten_non_m2o_include_entries.append(f"{_fr['relation_name']}: true")

    # auto-create FK props are excluded from service params (pre-created in transaction)
    auto_create_oto_fk_props = {r['prop_name'] for r in auto_create_oto_rels}
    # all OTO FK props are excluded from field categorisation (never treated as plain text fields)
    all_oto_fk_props = {r['prop_name'] for r in one_to_one_rels}

    # Parent prop infos: exclude id, timestamps, auto-create OTO FK props, and
    # x-server-value fields with no override_permission (client can never supply
    # them at all — see server_value_fields below). Fields WITH override_permission
    # stay in parent_prop_infos so the raw client value still flows through as a
    # service parameter (the service decides whether to honor or discard it).
    # Selector OTO FK props ARE included — they flow through the form as autocomplete values
    parent_props = [
        k for k in filtered_props
        if k not in _EXCLUDE_ID_TS and k not in auto_create_oto_fk_props
        and k not in _server_value_no_override_props
    ]
    parent_prop_infos = [
        {'prop': p, 'var_name': safe_var_name(p), 'def': filtered_props[p]}
        for p in parent_props
    ]
    # Plain readonly fields (x-readonly-fields / x-readonly) must never be read
    # from client input at all (cmd_945) — not FormData, not a POST/PUT body,
    # not even as a service-function parameter. readonly_fields_create_reject
    # already excludes x-server-value fields (those have their own dedicated,
    # server-resolved value — see server_value_data_lines below).
    #
    # parent_prop_infos itself stays the FULL set (readonly fields included):
    # normalizeSnapshot()/getCurrentSnapshot() (snapshot_field_mappings below)
    # need every persisted column a client could actually have seen, readonly
    # ones included, for assertNotStale's staleness comparison — that is a
    # read of the *persisted* value, not of client input, so it is unaffected
    # by this exclusion. The one deliberate narrowing of that "every column"
    # rule is write-only fields (see snapshot_field_mappings below,
    # app-generator#576): the client never sees those at all, on any read
    # path, so there is no "value the client saw" to compare against.
    # client_prop_infos is
    # the narrower set for every consumer that reads a value the client supplied:
    # the service function's own parameter list, the object passed to
    # validate()/validateCustomRules, and the FormData/JSON-body extraction
    # (_build_form_data_gets, REST route body destructuring, service call args).
    _ro_client_exclude = set(readonly_fields_create_reject)
    client_prop_infos = [p for p in parent_prop_infos if p['prop'] not in _ro_client_exclude]
    parent_params = ', '.join(p['var_name'] for p in client_prop_infos)
    parent_params_with_types = ', '.join(
        f"{p['var_name']}: {get_ts_type(p['def'])}" for p in client_prop_infos
    )
    # org_id_client_writable (cmd_946d, #486 regression fix): service.ts's
    # should_filter_by_org guard (`if (organizationId) { ... }`) validates a
    # CLIENT-SUPPLIED organization_id value before it gets written — it is
    # not the entity's primary org-scope enforcement (that lives in the
    # org-filtered findFirst pre-fetch added by cmd_452's GAP-2 fix, present
    # in every should_filter_by_org REST route/Server Action update path
    # regardless of this flag). The guard therefore only makes sense, and
    # only compiles, when organization_id is actually one of the function's
    # parameters — i.e. still present in client_prop_infos. #486 (cmd_945)
    # started excluding readonly fields (x-readonly-fields) from
    # client_prop_infos/parent_params_with_types entirely, so an org-scoped
    # entity with organization_id declared readonly (e.g. a Proxy View like
    # asn_status) generates a guard referencing an `organizationId` that no
    # longer exists as a parameter — TS2304. When organization_id isn't
    # client-writable there is no client-supplied value to validate, so the
    # guard is correctly omitted rather than patched to reference a
    # parameter that would have no legitimate value to receive.
    # issue #681: scan _all_parent_rels_raw (unfiltered), not parent_rels
    # (OTO-excluded) — same has_org_rel fix above, applied here too so a
    # client-writable organization_id FK marked one-to-one still gets its
    # create/update-time foreign-org validation guard (G3.1/G3.4).
    _org_fk_prop = next((r['prop_name'] for r in _all_parent_rels_raw if r['target'] == 'organization'), None)
    org_id_client_writable = bool(
        should_filter_by_org and _org_fk_prop and _org_fk_prop not in _ro_client_exclude
    )
    # fk_write_checks: every client-writable FK except those to organization
    # and user (see _fk_reference_check). service.ts verifies, before the value
    # is written, that the referenced row is reachable by the actor -- the
    # target's organization, x-self-only and read permission, the conditions its
    # own list and detail reads apply (lib/_reachability.ts, lib/_fk_reference.ts).
    fk_write_checks = []
    _client_var_by_prop = {p['prop']: p['var_name'] for p in client_prop_infos}
    for _r in _all_parent_rels_raw:
        _t = _r['target']
        if _r['prop_name'] not in _client_var_by_prop:
            continue
        _check = _fk_reference_check(schema, _t)
        if _check is None:
            continue
        fk_write_checks.append({
            'prop': _r['prop_name'],
            'var': _client_var_by_prop[_r['prop_name']],
            'target': _t,
            'self_only': _check['self_only'],
            'required': bool(_r.get('required')),
        })
    # x-server-value fields never go through the generic "just write the client
    # value" line below — server_value_data_lines (built further down) supplies
    # a dedicated, server-resolved line for each of them instead.
    #
    # Plain readonly fields are skipped too, reusing _ro_client_exclude above:
    # omitting the key lets the column's own Prisma @default apply
    # (shipment_line.status's motivating case: a required, non-nullable enum
    # with @default(picked) — passing an explicit `status: null` made the
    # query engine reject the whole create with a confusing "Argument
    # `shipment` is missing" error, not a status error).
    _base_data_lines = [
        f"        {p['prop']}: {_normalized_value_expr(p['prop'], p['var_name'], p['def'])},"
        for p in parent_prop_infos
        if p['prop'] not in _server_value_prop_names and p['prop'] not in _ro_client_exclude
    ]

    # server_value_fields: template-facing list for service.ts.jinja2's per-field
    # actorId resolution (cmd_565). Built here (not earlier) because it needs
    # var_name, which parent_prop_infos above already derived consistently via
    # safe_var_name() for the override_permission-bearing subset.
    _pp_var_by_prop = {p['prop']: p['var_name'] for p in parent_prop_infos}
    server_value_fields = [
        {
            'prop': _svfn,
            'var_name': _pp_var_by_prop.get(_svfn, safe_var_name(_svfn)),
            'override_permission': _svmeta['override_permission'],
        }
        for _svfn, _svmeta in _server_value_fields_raw.items()
    ]
    server_value_override_fields = [f for f in server_value_fields if f['override_permission']]

    _svc_pre_lines: list[str] = []
    _svc_data_lines: list[str] = []
    for _svf in server_value_fields:
        _sv_prop, _sv_var, _sv_op = _svf['prop'], _svf['var_name'], _svf['override_permission']
        _sv_value_var = f'_{_sv_var}Value'
        if _sv_op:
            _sv_perms_var = f'_{_sv_var}Perms'
            _svc_pre_lines.append(
                f"    const {{ permissions: {_sv_perms_var} }} = await getModelPermissions('{model}', actorId);"
            )
            _svc_pre_lines.append(
                f"    const {_sv_value_var} = ({_sv_var} && {_sv_perms_var}.{_sv_op}) ? {_sv_var} : actorId;"
            )
            _svc_pre_lines.append(
                f"    const _{_sv_var}Overridden = Boolean({_sv_var}) && {_sv_value_var} !== {_sv_var};"
            )
        else:
            _svc_pre_lines.append(f"    const {_sv_value_var} = actorId;")
        _svc_data_lines.append(f"        {_sv_prop}: {_sv_value_var},")
    server_value_pre_create_code = '\n'.join(_svc_pre_lines)
    server_value_data_lines = '\n'.join(_svc_data_lines)

    # _server_value_overrides (cmd_565 【四】): REST callers learn when their
    # submitted value for an override-capable field was silently replaced with
    # actorId for lack of permission — "黙って捨てるな". Not built for the
    # plain-actor form (no override capability => nothing to be transparent
    # about; that field's client value was never accepted, unchanged since cmd_556).
    server_value_overrides_build_code = ''
    if server_value_override_fields:
        _svo_lines = ["    const _serverValueOverrides: Record<string, string> = {};"]
        for _svof in server_value_override_fields:
            _svo_lines.append(
                f"    if (_{_svof['var_name']}Overridden) _serverValueOverrides['{_svof['prop']}'] = 'overridden';"
            )
        server_value_overrides_build_code = '\n'.join(_svo_lines)
    # FK data lines for auto-create OTO targets (e.g. approvable_id: approvable.id,)
    one_to_one_fk_data_lines = '\n'.join(
        f"        {r['prop_name']}: {r['relation_name']}.id,"
        for r in auto_create_oto_rels
    )
    parent_data_obj = '\n'.join(
        _base_data_lines + ([one_to_one_fk_data_lines] if one_to_one_fk_data_lines else [])
    )
    # Read-only fields are preserved on update: omit them from the update `data` so
    # Prisma leaves the stored value untouched. x-server-value fields are included
    # in this skip too (their own dedicated server_value_data_lines writes them
    # instead). Plain readonly fields are no longer even parameters (see
    # client_prop_infos above, cmd_945) — this filter still runs over the FULL
    # parent_prop_infos because x-server-value-with-override fields DO remain
    # parameters and must still be skipped here.
    _ro_update_skip = set(readonly_fields)
    parent_data_obj_update = '\n'.join(
        f"        {p['prop']}: {_normalized_value_expr(p['prop'], p['var_name'], p['def'])},"
        for p in parent_prop_infos if p['prop'] not in _ro_update_skip
    )
    # validate()/validateCustomRules must never see a plain readonly field's
    # value at all (cmd_945) — it can only ever be the client's absent-from-
    # form/body value, never the field's real persisted value, so a custom
    # rule that inspects it directly (rather than prevRow, which IS the real
    # persisted value) would be validating garbage. client_prop_infos already
    # excludes those fields entirely.
    validation_data_obj  = '\n'.join(
        f"      {p['prop']}: {_normalized_value_expr(p['prop'], p['var_name'], p['def'])},"
        for p in client_prop_infos
    )
    # Synthetic object spreading created record with nested auto-create OTO stubs for afterCreate
    one_to_one_spread = ', '.join(
        f"{r['relation_name']}: {{ id: created.{r['prop_name']} }}"
        for r in auto_create_oto_rels
    )
    one_to_one_include = ''  # not used with explicit creation approach

    # Snapshot (app-generator#576): a write-only field (is_write_only_prop --
    # password, api_key, ...) is never returned to the client on any read
    # path (get{{Parent}}Detail(), getters.ts.jinja2 -- see
    # write_only_field_names above), so the `src` prop a form component
    # receives, and therefore the `srcSnapshotRaw` it round-trips back on
    # Save, structurally has no key for that field at all. normalizeValue()
    # maps that always-missing key to `null` regardless of the field's real
    # persisted value, while getCurrentSnapshot() below reads the real
    # column straight off the row. For any actor whose write-only field is
    # ever non-null (every credentials-registered user has a non-null
    # `password` from day one; any user who has generated an api_key has a
    # non-null `api_key`), that guarantees expectedSnapshot != currentSnapshot
    # on that single field alone -- assertNotStale() then throws CONFLICT on
    # literally every update, independent of what the user actually changed.
    # Confirmed empirically (subtask_1068a): reproduces on a plain Save with
    # zero field changes, for a credentials account, at both 6e8028ef and
    # 7fb11bbc (i.e. it predates PR#564/#563 -- not a regression from either).
    #
    # A write-only field can only ever be legitimately changed via this same
    # update path (there is no separate route that writes password/api_key
    # out-of-band), and the client can never truthfully report its current
    # value to compare against in the first place -- so unlike every other
    # compared column, including it here can never detect a real concurrent
    # edit, only manufacture a guaranteed false positive. Excluding it here
    # completes cmd_801's own read-path fix (get_write_only_field_names) by
    # applying the same predicate to this second consumer of
    # parent_prop_infos, rather than weakening assertNotStale()'s protection
    # for any field a legitimate race can actually occur on.
    snapshot_field_mappings = '\n'.join(
        f"    {p['prop']}: normalizeValue(safeSnapshot.{p['prop']}, '{_normalize_kind(p['def'])}'),"
        for p in parent_prop_infos
        if p['prop'] not in write_only_field_names
    )

    # Form data gets (for actions / API POST). Never emits a data.get() line
    # for a plain readonly field (cmd_945) — client_prop_infos already
    # excludes them.
    form_data_gets = _build_form_data_gets(client_prop_infos, set(model_def.get('required') or []))

    # Children (full analysis)
    children_data    = _build_child_data(children_raw, model, schema, parent_rels_raw)
    non_comment_ch   = [c for c in children_data if c.get('output_type') != 'comments']
    # Detect bridge-based comments via one-to-one rel to 'commentable'
    commentable_rel = next((r for r in one_to_one_rels if r['target'] == 'commentable'), None)
    if commentable_rel:
        comment_children = [{'bridge': True, 'property_name': commentable_rel['relation_name'], 'name': 'comment'}]
    else:
        comment_children = [c for c in children_data if c.get('output_type') == 'comments']
    # Detect bridge-based attachments via one-to-one rel to 'attachable'. The
    # `attachments` child carries Prisma-only `encrypted_original_name`/`name_iv`
    # columns (not declared in json_schema.yaml — see cmd_356) that must never
    # reach a client component; get{{parent}}Detail() decrypts+strips them
    # server-side before this object is handed to FormView/FormUpsert.
    attachable_rel = next((r for r in one_to_one_rels if r['target'] == 'attachable'), None)
    attachable_attachments_prop = None
    if attachable_rel:
        attachable_attachments_prop = next(
            (c['property_name'] for c in attachable_rel['children'] if c['child_name'] == 'attachment'),
            None,
        )
    # attachment.type's own TS type (plain `number` by default, or the
    # nativeEnum literal union once attachment.type has been migrated to a
    # Prisma enum) -- mirrors the field's real type in the decrypt/strip
    # cast above so it doesn't silently drift from lib/attachment/actions.ts.
    #
    # _raw_def(), not a bare schema['definitions']['attachment'] lookup
    # (cmd_788, same class of gap generators.py's own module-level
    # attachment_type_ts() docstring documents fixing at its call site for
    # subtask_769d): post build_user_schema.py, `attachment`'s definitions
    # entry is `allOf: [$ref: '#/definitions/__attachment']` (Stage 4's
    # standard indirection -- not specific to x-generate:true), so the bare
    # `.get('properties')` lookup here silently returned {} and this always
    # fell back to the 'number' default in every real run, not just an
    # x-generate:true one. Only surfaced now because cmd_788's
    # SingleAttachmentFk union type-checks this value strictly, where the
    # pre-existing `as unknown as Array<...>` cast on the has_attachable
    # decrypt/strip block above silently absorbed the same wrong value.
    attachment_type_prop = (_raw_def('attachment', schema).get('properties') or {}).get('type')
    attachment_type_ts = get_ts_type(attachment_type_prop) if attachment_type_prop else 'number'
    # Embedded children: exclude independent list children (have own pages; shown read-only here).
    # Non-independent mandatory-FK list children (no own page) are embedded with full CRUD.
    # Many-to-many and optional-FK list children (use_connect=True) use connect/set.
    #
    # `embedded_ch` still includes an independent child once its output_type
    # is no longer 'list' (a grid-style embed, issue #520/PR#528) -- that
    # inclusion is needed downstream (generators.py's column_def_context /
    # form_upsert_context) so the read-only grid columns hook and JSX still
    # get generated for it. It is exported as ctx['non_comment_ch'] below,
    # unchanged.
    #
    # Uses `nested_writable`, not `is_independent` directly (issue #609):
    # an approval-lines child with its own list/view page is independent
    # (own dedicated CRUD page, so generators.py's readonly_indep_grid_ch
    # still renders it read-only on the parent form) but must still flow
    # through here so its nested-create/update code gets generated below --
    # nested_writable is True for exactly this shape even though
    # is_independent is also True. See the nested_writable comment in
    # _build_child_data above.
    embedded_ch      = [c for c in non_comment_ch if c['use_connect'] or c.get('output_type') != 'list' or c['nested_writable']]

    # `write_ch` narrows `embedded_ch` further for every write-path plumbing
    # site below (service nested-create/update, route/action body fields,
    # add/update params, staleness snapshot): an independent child (own
    # x-generate permits new/edit) must be READ-ONLY from the parent
    # regardless of its output_type -- only the child's own CRUD route/
    # actions may write it (cmd_1047 ruling, issue #520/PR#528
    # follow-up). PR#528 lifted the restriction on an independent child
    # rendering embedded with a non-'list' output_type, but left this
    # write-path plumbing still treating it as writable -- e.g.
    # goods_receipt_line (x-approval + self-referencing FK) triggered a
    # TS2322 in lib/goods_receipt/service.ts because its own
    # goods_receipt_lineCreateWithoutGoods_receiptInput requires fields
    # (item, approvable) this generic nested-create body never supplies.
    # Uses `nested_writable`, not `is_independent` directly -- same #609
    # reasoning as embedded_ch above.
    write_ch = [c for c in embedded_ch if c['use_connect'] or c['nested_writable']]

    child_form_data_extractions = _build_child_form_data_extractions(write_ch)

    child_params_for_add    = ', '.join(
        f"{c['child_var']}Ids: string[]" if c['use_connect'] else f"{c['child_var']}Items: {c['field_type']}[]"
        for c in write_ch
    )
    child_params_for_update = ', '.join(
        f"{c['child_var']}Ids: string[]" if c['use_connect'] else f"{c['child_var']}Items: {c['field_type_with_id']}[]"
        for c in write_ch
    )
    child_args_for_call = ', '.join(
        f"{c['child_var']}Ids" if c['use_connect'] else f"{c['child_var']}Items"
        for c in write_ch
    )

    # cmd_652: expose every connect-style child's selected id list to
    # validateOnAdd/validateOnUpdate/afterCreate via `data['{{ property_name }}']`
    # — WITHOUT changing their `data: Record<string, unknown>` signature. This
    # is unconditional structural wiring (every entity's hand-written
    # validateCustomRules(), see lib/{{ model }}/service_validation_custom.ts,
    # can read any connect-style child selection it needs); the default
    # no-op stub simply ignores the extra keys, so this is inert unless a
    # hand-written hook opts in.
    _connect_child_data_lines = '\n'.join(
        f"      {c['property_name']}: {c['child_var']}Ids,"
        for c in write_ch
        if c['use_connect']
    )
    if _connect_child_data_lines:
        validation_data_obj = validation_data_obj + '\n' + _connect_child_data_lines
    # Owned (non-connect) children are exposed the same way: `data['{{ property_name }}']` is the array of
    # rows the caller submits. Keys are only added; no existing key changes meaning.
    _owned_child_data_lines = '\n'.join(
        f"      {c['property_name']}: {c['child_var']}Items,"
        for c in write_ch
        if not c['use_connect']
    )
    if _owned_child_data_lines:
        validation_data_obj = validation_data_obj + '\n' + _owned_child_data_lines

    child_nested_create = _build_child_nested_create(write_ch)
    child_nested_update = _build_child_nested_update(write_ch)
    bridge_child_update_code = _build_bridge_child_update(write_ch, model)
    # Explicit pre-create statements for auto-create OTO targets (e.g. const
    # approvable = await tx.approvable.create({ data: {} });). An x-bridge
    # bridge row is created with its child rows nested in it.
    _bridge_child_creates = _build_bridge_child_pre_create(write_ch, auto_create_oto_rels)
    one_to_one_pre_creates = '\n'.join(
        (
            f"    const {r['relation_name']} = await tx.{r['target']}.create({{\n"
            f"      data: {{\n{_bridge_child_creates[r['relation_name']]}\n      }},\n"
            f"    }});"
        ) if r['relation_name'] in _bridge_child_creates else
        f"    const {r['relation_name']} = await tx.{r['target']}.create({{ data: {{}} }});"
        for r in auto_create_oto_rels
    )
    # Parents that attach THIS entity to themselves through a nullable FK: the
    # search below narrows its options to records that are not attached yet.
    list_child_attach_callers = _list_child_attach_callers(schema, parent)
    child_attach_guard_create = _build_child_attach_guard(write_ch, model, for_update=False)
    child_fk_check_create = _build_child_fk_check(write_ch, for_update=False, schema=schema, model=model)
    child_fk_check_update = _build_child_fk_check(write_ch, for_update=True, schema=schema, model=model)
    # The delete side of the same rule: a record whose own foreign key, set
    # member or inline child row points at a row the actor cannot reach is not
    # deletable by that actor (assertDeleteReferencesReachable<Entity>).
    set_fk_checks = _set_fk_checks(write_ch, schema)
    child_fk_delete_checks = _child_fk_delete_checks(write_ch)
    delete_reference_check = bool(fk_write_checks or set_fk_checks or child_fk_delete_checks)
    child_attach_guard_update = _build_child_attach_guard(write_ch, model, for_update=True)
    child_exclusive_create_check = _build_child_exclusive_create_check(write_ch)
    child_exclusive_update_check = _build_child_exclusive_update_check(write_ch)
    child_exclusive_imports = exclusive_parents_service_imports(write_ch, can_update)
    child_assignee_notify_create_code = _build_child_assignee_notify_create_code(
        write_ch, parent, to_pascal_case(parent)
    )
    child_assignee_notify_update_code = _build_child_assignee_notify_update_code(
        write_ch, parent, to_pascal_case(parent)
    )

    # Self-parent relationship (for tree structures)
    self_parent_rel  = next((r for r in parent_rels_raw if r['target'] == model), None)
    self_parent_prop = self_parent_rel['prop_name'] if self_parent_rel else None

    # Detect mention fields on the shared comment entity (P2-1: encodeMentions on save).
    _comment_def = _raw_def('comment', schema)
    comment_has_mention = bool(commentable_rel or comment_children) and any(
        isinstance(fp, dict) and fp.get('x-mention') is True
        for fp in (_comment_def.get('properties') or {}).values()
    )

    # Comment actions code. The write actions run the parent entity's own access gates
    # (organization scope, x-self-only, x-filter-values, requireRecordPermission) -- see
    # _comment_parent_access_block.
    _comment_scope = {
        'should_filter_by_org': should_filter_by_org,
        'org_relationship_optional': org_relationship_optional,
        'is_self_only': is_self_only,
        'filter_values': filter_values,
    }
    # Mention candidate search: the picker is told which record the mention is for and the
    # server derives that record's organization (lib/mention/record_org.ts). An entity hosts a
    # mention picker through its comment thread or its own x-mention text fields.
    mention_record_resolver = ''
    if comment_has_mention or mention_fields:
        mention_record_resolver = _build_mention_record_resolver(
            parent, model, item_context_select, _comment_scope)

    if commentable_rel:
        comment_actions_code = _build_comment_actions_bridge(
            parent, model, has_assignee_id, comment_has_mention, item_context_select, _comment_scope)
    else:
        comment_actions_code = _build_comment_actions(
            comment_children, parent, model, has_assignee_id, comment_has_mention, item_context_select, _comment_scope)

    # Snapshot child mappings (for service). Uses write_ch, not embedded_ch:
    # an independent child is never touched by update{{parent}}'s own write,
    # so it must not participate in that update's stale-snapshot comparison
    # either (its own route/actions has its own concurrency handling).
    # An x-bridge child sits under `<bridge>` in the stored row but at the top
    # level in the snapshot the client sends back (the getter flattens it), so
    # its mapping reads either shape.
    snapshot_child_mappings = '\n'.join(
        (
            f"    {c['property_name']}: normalizeChildRefs(safeSnapshot.{c['property_name']}"
            f" ?? (safeSnapshot.{c['bridge_via']['relation']} as Record<string, unknown> | null | undefined)"
            f"?.{c['property_name']}),"
        ) if c.get('bridge_via') else
        f"    {c['property_name']}: normalizeChildRefs(safeSnapshot.{c['property_name']}),"
        for c in write_ch
    )
    snapshot_include_props = (
        ',\n    include: {\n      ' +
        ',\n      '.join(_child_select(c, "{ select: { id: true } }")[0] for c in write_ch) +
        '\n    }'
        if write_ch else ''
    )

    # Selection targets (page_new, page_edit)
    selection_targets = _get_selection_targets(children_raw, parent_rels_raw, schema, model)
    # Selection targets whose picker must offer only records that are not
    # attached to a parent yet (one-to-many list child, nullable link). A target
    # the parent also reaches through a plain many-to-one FK keeps its full
    # initial list: both pickers share one list.
    _model_props = _raw_def(model, schema).get('properties', {})
    _plain_fk_targets = {
        r['target'] for r in parent_rels_raw
        if (_model_props.get(r['prop_name'], {}).get('x-relationship') or {}).get('type') == 'many-to-one'
    }
    list_child_attach_targets = [
        c['name'] for c in children_raw
        if c['name'] != model and c['name'] not in _plain_fk_targets
        and _list_child_attach_fk(c, schema, model)
    ]
    # Extend with bridge parent targets so child forms load parent entity autocomplete options

    # Required FK relation fields (cmd_516 Option B, page_new blocking check):
    # a required many-to-one FK or required selector-OTO FK whose target the
    # current user can't read makes /new unsubmittable (there is no way to
    # populate the field), so the New page must block with an explanatory
    # message instead of rendering a create form that can never succeed. Each
    # entry's `field_key` matches the same Fields-namespace i18n key
    # _autocomplete_rel_jsx() already uses for the field's label.
    #
    # `init_var` is pre-computed here rather than rebuilt from `target` in
    # the template (cmd_704 [2-a]): parent_rels_raw entries
    # are destructured in page_new.tsx.jinja2's Promise.all as
    # `initial{Target}s`, but selector_oto_rels entries are destructured as
    # `initialAvailable{Target}s` — a naming split the template can't see if
    # it reconstructs the name from `target` alone.
    required_relation_fields = [
        {
            'prop_name': r['prop_name'],
            'target': r['target'],
            'field_key': to_camel_case(r['prop_name'].removesuffix('_id') if r['prop_name'].endswith('_id') else r['prop_name']),
            'init_var': f"initial{to_pascal_case(r['target'])}s",
        }
        for r in parent_rels_raw
        if r.get('required')
    ] + [
        {
            'prop_name': r['prop_name'],
            'target': r['target'],
            'field_key': to_camel_case(r['prop_name'].removesuffix('_id') if r['prop_name'].endswith('_id') else r['prop_name']),
            'init_var': f"initialAvailable{to_pascal_case(r['target'])}s",
        }
        for r in selector_oto_rels
        if not r.get('nullable', True)
    ]

    # A required relation FK omitted from an update call (the UI's
    # AppFieldRelation permissionDenied branch doesn't let the acting user
    # pick or clear it; a bare API PUT may omit it entirely) must NOT be
    # treated as a validation failure — it must fall back to the record's
    # current value in the DB, since the caller has no way to supply a
    # different one. Placed in the shared service layer so both the API
    # route and the form's server action get the guarantee. See
    # docs/knowledge/fk-read-permission-graceful-degradation.md. Built from
    # client_prop_infos, not the full parent_prop_infos: a plain readonly FK
    # is never a service parameter at all (cmd_945), so it can never need this
    # fallback either — the guard below (`f['prop_name'] in _prop_to_var`)
    # correctly skips it rather than referencing an undeclared variable.
    _prop_to_var = {p['prop']: p['var_name'] for p in client_prop_infos}
    fk_preservation_update_code = '\n'.join(
        f"    if (!{_prop_to_var[f['prop_name']]}) {{\n"
        f"      const _fkFallback = await tx.{model}.findUnique({{ where: {{ id }}, select: {{ {f['prop_name']}: true }} }});\n"
        f"      {_prop_to_var[f['prop_name']]} = _fkFallback?.{f['prop_name']} ?? {_prop_to_var[f['prop_name']]};\n"
        f"    }}"
        for f in required_relation_fields
        if f['prop_name'] in _prop_to_var
    )

    # Field categorisation (for FormUpsert / FormView)
    # Use all_oto_fk_props to exclude BOTH auto-create and selector OTO FK props from plain field treatment
    _direct_attachment_fk_props = {r['prop_name'] for r in direct_attachment_rels}
    field_categories = _categorize_form_fields(
        filtered_props, parent_rels_raw, gen_cfg, all_oto_fk_props, _direct_attachment_fk_props,
    )

    # Default props (page_new)
    def _default_value(k: str, defn: dict) -> str:
        actual = _get_actual_type(defn)
        fmt    = defn.get('format')
        is_req = k in (model_def.get('required') or [])
        is_null = _is_nullable(defn)
        # A field excluded from `required:` while remaining DB non-nullable
        # always has *some* Prisma `@default(...)` supplying the value on
        # create (derive_raw_entity: `not pf.nullable and not pf.has_default`
        # is the only path into `required:`). schema_deriver deliberately
        # omits the `default:` json-schema key for Prisma *dynamic* defaults
        # (now(), cuid(), uuid(), ... -- cmd_574's "server-generated, no
        # meaning as a UI default"), so `'default' in defn` alone misses
        # exactly the now()-backed timestamp columns this check exists for
        # (cmd_594). This signature is the only surviving marker for that
        # case; a static `default:` also always satisfies it.
        has_db_default = 'default' in defn or (not is_req and not is_null)
        if actual == 'string' and fmt in ('date', 'date-time', 'time'):
            # Previously always 'null': an untouched field then submitted ''
            # (form_data_sets' `{sn}?.toISOString() || ''`), which the
            # non-nullable branch of _build_form_data_gets turns into
            # `new Date('')` (Invalid Date) -- passed straight through to
            # Prisma's create() call and crashing it, since this whole class
            # of field is exactly the "not required, but NOT NULL" one
            # (proj_g occurred_at symptom, cmd_594). Seed a writable "now"
            # instead, mirroring generators.py:_new_prop_val's DataGrid-child
            # seed for the same field class, so the field is never blank.
            if has_db_default:
                return 'new Date()'
            return 'null'
        if actual in ('integer', 'number'):
            if has_db_default and defn.get('default') is not None:
                schema_default = defn['default']
                return str(int(schema_default)) if actual == 'integer' else str(schema_default)
            return 'null'
        if actual == 'string':
            # Prisma nativeEnum-backed field: '' is not a member of the
            # literal union Prisma's client type expects, so the "new" form
            # must seed it with the schema's actual default (cmd_446 pilot).
            # `as const` prevents TS from widening the object-literal
            # property back to plain `string`, which would fail assignment
            # to the union-typed FormUpsert `src` prop.
            if defn.get('_prisma_native_enum_type') and 'default' in defn:
                return f"'{defn['default']}' as const"
            if defn.get('_prisma_native_enum_type') and is_null and isinstance(defn.get('enum'), list) and defn['enum']:
                # Nullable with no schema default (e.g. dashboard_widget's
                # stack_mode/group_by_bucket on the DataGrid-child path,
                # generators.py:_new_prop_val) — seeding with enum[0] would
                # fabricate meaning that was never chosen (an untouched
                # optional field silently becoming "the first listed
                # reason"), so leave it unset instead (cmd_1010). Mirrors
                # the nullable check generators.py's DataGrid-child seed
                # already had; this top-level path was missing it.
                return 'null'
            if defn.get('_prisma_native_enum_type') and isinstance(defn.get('enum'), list) and defn['enum']:
                # Required field with no schema default — a required
                # column can't be left empty, so fall back to the first
                # declared enum member so it still typechecks against the
                # nativeEnum literal union.
                return f"'{defn['enum'][0]}' as const"
            if isinstance(defn.get('enum'), list) and defn['enum']:
                # Plain (non-nativeEnum) string-enum field, e.g.
                # inventory_movement.status: a Prisma `String @default(...)`
                # column, not a Prisma enum type, so no literal-union type to
                # satisfy (no `as const` needed) -- but it is now validated as
                # forced-required whenever non-nullable (cmd_472/R-2:
                # is_forced_required_field), so seeding '' here made the
                # "new" page's own client-side validation reject its own
                # untouched default value for a required field. A nullable
                # field never hits that forced-required check, so seeding
                # enum[0] there had no such justification -- it only
                # fabricated a choice nobody made (cmd_1010). Mirror the
                # nativeEnum branches above: schema default first, else
                # (nullable: '') or (required: the first enum member).
                if 'default' in defn:
                    return f"'{defn['default']}'"
                if is_null:
                    return "''"
                return f"'{defn['enum'][0]}'"
            # Plain (non-enum) string field with a Prisma `@default(...)`
            # (e.g. tenant_id String @default("default")): seed the writable
            # default instead of '' so an untouched field doesn't silently
            # overwrite it on create (cmd_594).
            if 'default' in defn:
                return f"'{defn['default']}'"
            return "''"
        if actual == 'boolean':
            # Was hardcoded 'false', ignoring `@default(true)` entirely --
            # an untouched field then always submitted explicit `false`
            # (form_data_sets always sends the toString()'d state, never
            # omits it), permanently overriding the DB default. Mirror
            # generators.py:_new_prop_val's DataGrid-child seed, which
            # already reads the schema default correctly (cmd_594).
            return str(defn.get('default', False)).lower()
        return 'null'

    parent_default_props = '\n'.join(
        f"    {k}: {_default_value(k, defn)},"
        for k, defn in filtered_props.items()
        if k not in _EXCLUDE_ID_TS and k != 'id' and k not in auto_create_oto_fk_props
    )

    # x-reservation (entity-level reservation config, Phase 1 = count mode, Phase 2 = item mode)
    _xres = model_def.get('x-reservation')
    reservation_config = None
    if _xres and isinstance(_xres, dict):
        _xres_mode = _xres.get('mode')
        if _xres_mode == 'count':
            _lines_prop = _xres.get('lines')
            _lines_entity = None
            if _lines_prop:
                for _ch in children_raw:
                    if _ch.get('property_name') == _lines_prop:
                        _lines_entity = _ch['name']
                        break
            _xres_result = _xres.get('result') or {}
            # allocationAudit defaults to True; set False when alloc entity has no creator/updater fields.
            _alloc_has_creator = _xres_result.get('allocationAudit', True)
            reservation_config = {
                'mode': 'count',
                'transaction_strategy': (_xres.get('transaction') or {}).get('strategy', 'conditional_update'),
                # OD-1: ledgerDomain reference key (only meaningful for strategy: ledger_transaction)
                'ledger_domain': (_xres.get('transaction') or {}).get('ledgerDomain'),
                'lines': _lines_prop,
                'lines_entity': _lines_entity,
                'pool': _xres.get('pool') or {},
                'request': _xres.get('request') or {},
                'policy': _xres.get('policy') or {},
                'result': _xres_result,
                'alloc_has_creator': _alloc_has_creator,
                'hasLines': bool(_lines_prop),
            }
            if not reservation_config['hasLines']:
                # ④A: count mode without lines — entity's own quantityField is the request quantity
                reservation_config['selfQuantityField'] = (
                    (_xres.get('request') or {}).get('quantityField', 'quantity')
                )
        elif _xres_mode == 'item' and not _xres.get('lines'):
            # Phase 2: item mode without lines (item+lines → Phase 3)
            _pool = _xres.get('pool') or {}
            _result = _xres.get('result') or {}
            _request = _xres.get('request') or {}
            _policy = _xres.get('policy') or {}
            # dateRange can be at request level (legacy) or inside request.criteria
            _criteria_raw = _request.get('criteria') or {}
            _dateRange_raw = _request.get('dateRange') or _criteria_raw.get('dateRange')
            _avail = _pool.get('availableStatus', 'available')
            _resrv = _pool.get('reservedStatus', 'reserved')
            _avail_src = _policy.get('availabilitySource')
            _uses_overlap = _avail_src == 'overlap'
            # updatePoolStatusOnReserve: overlap mode defaults false, status mode defaults true
            _update_pool_default = False if _uses_overlap else True
            _updates_pool = _policy.get('updatePoolStatusOnReserve', _update_pool_default)
            _exclude_statuses = _policy.get('excludePoolStatuses') or []
            reservation_config = {
                'mode': 'item',
                'pool': _pool,
                'policy': _policy,
                'result': _result,
                'request': _request,
                'statusField': _pool.get('statusField', 'status'),
                'availableStatus': _avail,
                'reservedStatus': _resrv,
                'available_status_ts': str(_avail) if isinstance(_avail, int) else f"'{_avail}'",
                'reserved_status_ts': str(_resrv) if isinstance(_resrv, int) else f"'{_resrv}'",
                'allocatedField': _result.get('allocatedField', ''),
                'criteria': {k: v for k, v in _criteria_raw.items() if k != 'dateRange'},
                'hasLines': False,
                'usesOverlapAvailability': _uses_overlap,
                'updatesPoolStatusOnReserve': _updates_pool,
                'excludePoolStatuses': _exclude_statuses,
            }
            if _dateRange_raw:
                reservation_config['dateRange'] = {
                    'startField': _dateRange_raw.get('start', 'start'),
                    'endField': _dateRange_raw.get('end', 'end'),
                }

    # x-splittable (cmd_296): dict form declares quantityField (+ optional
    # perPartRequired/parentField/splitResultField). UI (SplitActionSection) is
    # only injected when quantityField is present — the legacy bool form
    # (`x-splittable: true`) still gets the split API route (see generate.py)
    # but no UI/Σ validation.
    _xsplit = model_def.get('x-splittable')
    is_splittable = False
    split_config = None
    if isinstance(_xsplit, dict) and _xsplit.get('quantityField'):
        is_splittable = True
        # DP-B (cmd_424): forward sibling scalar field values into
        # SplitActionSection so its per-part autocomplete pickers can reach
        # them as context. Driven purely by the same 'x-autocomplete-context'
        # annotation on perPartRequired FK fields that generate.py's split UI
        # block reads (schema-structure signal, not an entity-name check —
        # see cmd_420 convention) — empty (byte-identical view render) unless
        # a perPartRequired relation field actually carries the annotation.
        _split_props = model_def.get('properties', {})
        _split_per_part = list(_xsplit.get('perPartRequired') or [])
        _split_context_fields = []
        for _pf in _split_per_part:
            for _cf in (_split_props.get(_pf, {}).get('x-autocomplete-context') or []):
                if _cf not in _split_context_fields:
                    _split_context_fields.append(_cf)
        split_config = {
            'quantity_field': _xsplit.get('quantityField'),
            'context_fields': _split_context_fields,
        }

    # Chart config
    xdisplay    = (model_def or {}).get('x-display') or {}
    chart_cfg   = xdisplay.get('chart') if isinstance(xdisplay, dict) else None

    # x-display table config
    xdisplay_table_raw = None
    if isinstance(xdisplay, list):
        xdisplay_table_raw = xdisplay
    elif isinstance(xdisplay, dict) and isinstance(xdisplay.get('table'), list):
        xdisplay_table_raw = xdisplay['table']
    has_chart = bool(chart_cfg)

    # Detect virtual columns: fields in x-display.table that are absent from both
    # model properties AND relation display names ({field}_id in properties).
    # Fields derived from a FK relation (e.g. role←role_id) are handled by the
    # existing relation system and must NOT be treated as virtual columns.
    _model_props_for_virtual = (model_def or {}).get('properties') or {}
    virtual_columns: list[dict] = []
    if xdisplay_table_raw:
        for _vitem in xdisplay_table_raw:
            _vfn = list(_vitem.keys())[0]
            _is_prop = _vfn in _model_props_for_virtual
            _is_rel  = f'{_vfn}_id' in _model_props_for_virtual
            if not _is_prop and not _is_rel:
                warnings.warn(
                    f"Virtual column '{_vfn}' on '{def_key}': in x-display.table but not in properties. "
                    "Treating as virtual — resolver expected at lib/{entity}/virtual_resolvers.ts"
                )
                virtual_columns.append({
                    'field_name': _vfn,
                    'field_pascal': to_pascal_case(_vfn),
                    'field_key': to_camel_case(_vfn),
                })

    # relation_filter_fields (app-generator#753): FK display columns with a
    # simple (single-column) labelField get a nested Prisma where/orderBy
    # clause in buildFilter/buildOrderBy instead of being silently dropped
    # by the flat FILTERABLE_FIELDS/SORTABLE_FIELDS allow-list (the client
    # already sends the relation name as `field` verbatim -- see
    # DataGridClient.tsx's reload(), unchanged by this fix). Scoped to (a)
    # FK columns actually shown in x-display.table (the existing UI-exposure
    # gate -- no new x-display flag needed) and (b) a plain single-column
    # labelField, same "simple labelField" guard used above for
    # searchable-relation-fields (composite/dotted labelFields stay out of
    # scope). Computed here (not in generators.py's page_list_context, which
    # this entity's getters.ts context snapshot is built before generate.py
    # ever calls) so getters.ts.jinja2 -- rendered from build_context()'s own
    # return dict -- actually receives it.
    #
    # Issue #1459: a dotted labelField (`test_plan.name`) is filterable too,
    # and since Issue #1464 a list labelField (`[test_plan.name, captured_at]`)
    # and a label column of any kind but Json / Bytes.
    # _relation_label_parts() checks every hop against schema.prisma (to-one
    # relations) and gives each part its column's kind; buildFilter /
    # buildOrderBy expand the parts into nested clauses (a one-text-column
    # label stays the `{ field }` entry it was). `relation_label_parts` holds
    # every filterable FK relation, shown in the table or not (the dashboard
    # widget filters offer them all, generators.dashboard_filter_spec);
    # checking all of them here makes an unsupported path fail generation
    # whether or not the list shows it.
    #
    # The `creator` / `updater` audit relations (labelled by `user.name`) are
    # sortable and filterable on every list whose model has them, as on the
    # dashboard, though the list shows no column for them.
    relation_label_parts: dict[str, list] = {}
    for _r in list(parent_rels_raw) + list(selector_oto_rels):
        _rprop = _r['prop_name']
        if _rprop.endswith('_id'):
            _rparts = _relation_label_parts(model, _rprop, _r.get('target') or '', _r.get('label_field'), schema)
            if _rparts is not None:
                relation_label_parts[_rprop[:-3]] = _rparts
    _relation_filter_fields: list[tuple[str, list]] = []
    if xdisplay_table_raw:
        for _vitem in xdisplay_table_raw:
            _rfn = list(_vitem.keys())[0]
            if _rfn in relation_label_parts:
                _relation_filter_fields.append((_rfn, relation_label_parts[_rfn]))
    for _audit_rel in ('creator', 'updater'):
        if _has_user_relation(model, _audit_rel) and all(n != _audit_rel for n, _ in _relation_filter_fields):
            _relation_filter_fields.append((_audit_rel, [{'path': 'name', 'kind': 'string'}]))
    relation_filter_fields_quoted = ', '.join(
        f"'{_rel}': {relation_filter_ts(_parts)}" for _rel, _parts in _relation_filter_fields
    )

    # Detail def for custom components (entity-level: list of components, plural key).
    # Each item: {name, path?, target?}. Default target is ['list'] (backward compat).
    detail_def = schema['definitions'].get(def_key, {})
    _xcc_list_raw = detail_def.get('x-custom-components') or []
    # x-version-of identity: mount the standard VersionHistory section unless the
    # author declared x-custom-components themselves (any value, `[]` included).
    if 'x-custom-components' not in detail_def and any(
        v['identity'] == def_key for v in version_of_entities(schema)
    ):
        _xcc_list_raw = [{
            'name': 'VersionHistory',
            'target': ['view'],
        }]
    if not isinstance(_xcc_list_raw, list):
        raise ValueError(
            f"x-custom-components on '{def_key}' must be a list of component objects; "
            f"got {type(_xcc_list_raw).__name__}"
        )
    def _jsx_props_str(props_dict: dict) -> str:
        """Serialize a dict of props to a JSX attribute string, e.g. 'showImages={false} showFiles={true}'."""
        parts = []
        for k, v in props_dict.items():
            if isinstance(v, bool):
                parts.append(f'{k}={{{str(v).lower()}}}')
            elif isinstance(v, (int, float)):
                parts.append(f'{k}={{{v}}}')
            else:
                parts.append(f'{k}="{v}"')
        return ' '.join(parts)

    _xcc_items = []
    for _item in _xcc_list_raw:
        if not isinstance(_item, dict) or not _item.get('name'):
            continue
        _xcc_items.append({
            'name': _item['name'],
            'path': _item.get('path'),
            'target': _item.get('target') or ['list'],
            'props_jsx': _jsx_props_str(_item.get('props') or {}),
            'props': _item.get('props') or {},
        })
    # Per-target lists. Each entry is {name, path?, props_jsx} so templates can iterate.
    entity_custom_components = [
        {'name': i['name'], 'path': i['path'], 'props_jsx': i['props_jsx'], 'props': i['props']}
        for i in _xcc_items if 'list' in i['target']
    ]
    entity_view_components = [
        {'name': i['name'], 'path': i['path'], 'props_jsx': i['props_jsx'], 'props': i['props']}
        for i in _xcc_items if 'view' in i['target']
    ]
    entity_edit_components = [
        {'name': i['name'], 'path': i['path'], 'props_jsx': i['props_jsx'], 'props': i['props']}
        for i in _xcc_items if 'edit' in i['target']
    ]

    # Service args helpers. client_prop_infos, not parent_prop_infos: this
    # feeds the REST route's add{Parent}/update{Parent} call (cmd_945) — a
    # plain readonly field is no longer a parameter of those functions at all.
    parent_service_args = ', '.join(
        f"{p['var_name']} ?? null" if _is_nullable(p['def']) else p['var_name']
        for p in client_prop_infos
    )
    # Update-side counterpart for write-only fields (password, api_key, ...):
    # an omitted field must leave the stored value unchanged, as it does on the
    # Server Action path. `?? null` would reach the service as an explicit
    # clear; '' is the service's "no new value" sentinel (see
    # _normalized_value_expr), so an omitted field is passed as ''.
    parent_service_args_update = ', '.join(
        f"{p['var_name']} ?? ''" if is_write_only_prop(p['def'])
        else (f"{p['var_name']} ?? null" if _is_nullable(p['def']) else p['var_name'])
        for p in client_prop_infos
    )
    child_service_args = ', '.join(
        f"{c['child_var']}_ids ?? []" if c['use_connect'] else f"{c['property_name']} ?? []"
        for c in write_ch
    )
    # Update-side counterpart (Issue #777): an omitted relation/child-list
    # field leaves the existing relation unchanged instead of clearing it.
    child_service_args_update = ', '.join(
        _child_current_value_fallback(
            c, model, 'id',
            f"{c['child_var']}_ids" if c['use_connect'] else c['property_name'],
        )
        for c in write_ch
    )

    # Getters: include entries (list page).
    # When a relation's labelField walks through deeper m2o/o2o (e.g.
    # `patient_rel.patient.name`), the include must mirror that chain so
    # Prisma actually loads the data the label expression dereferences.
    from helpers.label_field import build_label_expression, label_parts, render_prisma_include, resolve_label_paths

    def _write_only_narrowed_include(relation_name: str, target: str, label_field=None) -> str | None:
        """Prisma include fragment for a to-one/to-many FK relation whose
        target entity carries write-only fields (password/api_key-shaped
        columns; see get_write_only_field_names). A plain FK relation
        fetch (`{relation}: true`) pulls every scalar column of the
        target row unconditionally -- target-entity write-only masking
        (is_write_only_prop / getters.ts's `{{ parent_camel }}Safe`
        destructure) only ever applies to an entity's OWN top-level
        fields, never to a row reached through another entity's nested
        FK include, so a credential column on the target leaks straight
        through detail/list/search responses for every entity that has
        an FK to it (subtask_854a/854b). Narrows the fetch down to
        `{relation}: { select: { id: true, <label>: true } }` -- the same
        shape already used for the creator/updater audit columns.
        Returns None when target has no write-only fields, so the
        caller's existing `: true` behavior is unaffected (no regression
        for the common case).
        """
        if not target:
            return None
        target_props = _raw_def(target, schema).get('properties', {}) or {}
        if not get_write_only_field_names(target_props):
            return None
        label = label_field if isinstance(label_field, str) and label_field else 'name'
        return f"{relation_name}: {{ select: {{ id: true, {label}: true }} }}"

    def _include_entry_for_rel(rel: dict) -> str:
        target = rel.get('target', '')
        label_field = rel.get('label_field')
        if not target or not label_field or label_field == 'name':
            narrowed = _write_only_narrowed_include(rel['relation_name'], target, label_field)
            if narrowed:
                return narrowed
            return f"{rel['relation_name']}: true"
        try:
            built = build_label_expression('item', label_field, target, schema)
        except ValueError:
            return f"{rel['relation_name']}: true"
        nested = built.get('prisma_include') or {}
        if not nested:
            return f"{rel['relation_name']}: true"
        return f"{rel['relation_name']}: {{ include: {{ {render_prisma_include(nested)} }} }}"

    include_entries_list = [_include_entry_for_rel(r) for r in parent_rels]
    # Selector OTO rels are included in list so the relation column can be displayed
    include_entries_list.extend(_include_entry_for_rel(r) for r in selector_oto_rels)
    # NOTE: direct-attachment FK rels (x-relationship type: direct) are
    # deliberately NOT added here. include_props_list also feeds the
    # list-page getter, and how a direct-attachment field should render as a
    # DataGrid child cell is still an open design question (a separate,
    # not-yet-landed change is tracking it). Pulling the relation into the
    # list-page include now would leak encrypted_original_name/name_iv into
    # a query path this change never audited for the strip-before-client
    # treatment get{Parent}Detail() applies below, and would silently commit
    # to a list-cell rendering this change deliberately does not decide.
    # Only include_props_detail (get{Parent}Detail -- FormUpsert/FormView,
    # the only two surfaces this change targets) gets it, below.
    include_props_list   = ', '.join(include_entries_list)

    # searchXxxOptions returns target rows for OTHER entities' autocompletes.
    # Each consumer renders the label using its OWN labelField path, so the
    # search include must be the union of (a) the target's own parent_rels
    # (above) and (b) any cross-entity labelField paths that point at this
    # entity. Without (b), e.g. lifestyle's form-side label expression
    # `item.patient_rel?.patient?.name` would resolve to '' because
    # searchCheckupOptions wouldn't have included `patient_rel.patient`.
    def _merge_include(dst: dict, src: dict) -> dict:
        for k, v in src.items():
            if k not in dst:
                dst[k] = v
            else:
                # Both must end up as nested includes.
                if dst[k] is True and isinstance(v, dict):
                    dst[k] = v
                elif isinstance(dst[k], dict) and v is True:
                    pass  # keep richer one
                elif isinstance(dst[k], dict) and isinstance(v, dict):
                    inner_dst = dst[k].setdefault('include', {})
                    inner_src = v.get('include', {}) or {}
                    _merge_include(inner_dst, inner_src)
        return dst

    consumer_includes: dict = {}
    for other_def in schema.get('definitions', {}).values():
        if not isinstance(other_def, dict):
            continue
        for other_prop_name, other_prop in (other_def.get('properties', {}) or {}).items():
            if not isinstance(other_prop, dict):
                continue
            other_rel = other_prop.get('x-relationship') or {}
            if other_rel.get('target') != entity['model']:
                continue
            other_label = other_rel.get('labelField')
            if not other_label:
                continue
            try:
                other_built = build_label_expression('item', other_label, entity['model'], schema)
            except ValueError:
                continue
            _merge_include(consumer_includes, other_built.get('prisma_include') or {})

    # Union: take own includes (already deepened by labelField on this entity)
    # and merge in the cross-entity consumer paths.
    own_include_dict: dict = {}
    for r in list(parent_rels) + list(selector_oto_rels):
        target = r.get('target', '')
        label_field = r.get('label_field')
        if not target or not label_field:
            own_include_dict[r['relation_name']] = True
            continue
        try:
            built = build_label_expression('item', label_field, target, schema)
        except ValueError:
            own_include_dict[r['relation_name']] = True
            continue
        nested = built.get('prisma_include') or {}
        if not nested:
            own_include_dict[r['relation_name']] = True
        else:
            own_include_dict[r['relation_name']] = {'include': nested}

    search_include_dict: dict = {}
    _merge_include(search_include_dict, own_include_dict)
    _merge_include(search_include_dict, consumer_includes)
    # own_include_dict/consumer_includes are built independently of
    # _include_entry_for_rel above (they also fold in cross-entity
    # labelField paths via _merge_include), so the write-only narrowing
    # has to be reapplied here rather than inherited from that function.
    # Only narrows a key that is STILL a bare `True` after both merges --
    # if some other entity's labelField path needs a deeper include
    # through this relation, that need is left as-is (no such case
    # exists in any known consumer schema today; see subtask_854b report).
    search_write_only_narrow: dict = {}
    for r in list(parent_rels) + list(selector_oto_rels):
        narrowed = _write_only_narrowed_include(r['relation_name'], r.get('target', ''), r.get('label_field'))
        if narrowed:
            search_write_only_narrow[r['relation_name']] = narrowed
    search_include_entries = [
        search_write_only_narrow[k] if v is True and k in search_write_only_narrow
        else render_prisma_include({k: v})
        for k, v in search_include_dict.items()
    ]
    search_include_props_list = ', '.join(search_include_entries)

    # Comment/mention creator avatar select (cmd_803): `user.image` is a
    # direct-attachment FK (x-relationship type:direct) in schemas that have
    # adopted it, but still a plain `format: uri` string column in schemas
    # that haven't. The two need different Prisma select shapes — a relation
    # select vs a scalar `true` — or the mismatched one fails to build
    # (TS2322/TS2551). Branch on the *consuming* schema's own `user` entity
    # rather than assuming the shape unconditionally.
    _creator_avatar_select = (
        "image: { select: { id: true } }"
        if any(r['relation_name'] == 'image' for r in get_direct_attachment_fk_props(_raw_def('user', schema)))
        else "image: true"
    )

    child_include_entries = []
    for c in children_raw:
        cn       = c['name']
        prop     = c['property_name']
        out_type = c.get('output_type')
        cdef     = _raw_def(cn, schema)
        if out_type == 'comments':
            child_include_entries.append(
                f"{prop}: {{ include: {{ creator: {{ select: {{ id: true, name: true, {_creator_avatar_select} }} }},"
                f" reactions: {{ select: {{ type: true, user_id: true }} }} }},"
                f" orderBy: {{ created_at: 'asc' }} }}"
            )
        elif not cdef.get('properties'):
            child_include_entries.append(f"{prop}: true")
        else:
            # write-only check takes priority over the child_rels-based
            # deep-include logic below: a write-only-bearing child target
            # (e.g. role.users / organization.users -> user) must never
            # get its full row fetched via `{prop}: true` or a nested
            # `{prop}: { include: {...} } }`, regardless of whether it
            # also has its own FK relations to include.
            narrowed = _write_only_narrowed_include(prop, cn)
            if narrowed:
                child_include_entries.append(narrowed)
                continue
            child_rels_raw = get_parent_relationships(cdef)
            # Exclude only the structural parent FK (avoid circular include).
            # Another FK on the child that happens to target the same model for
            # a different purpose must stay in the fetched include. A
            # many-to-many child has no structural parent FK at all.
            if out_type == 'list' and (c.get('relationship') or {}).get('type') == 'many-to-many':
                parent_fk_props = set()
            else:
                parent_fk_props = resolve_parent_fk_props(c, cdef, model)
            child_rels = [r for r in child_rels_raw if r['prop_name'] not in parent_fk_props]
            if not child_rels:
                child_include_entries.append(f"{prop}: true")
            else:
                # Merge nested includes into the child's include map. Shared
                # by both the child's-own-FK-labelField pass below and the
                # parent's label_field-on-this-child pass that follows it.
                def _merge_into_child(ci: dict, src: dict):
                    for k, v in src.items():
                        if v is True:
                            ci[k] = True
                        else:
                            include_val = v.get('include') if isinstance(v, dict) and 'include' in v else v
                            existing = ci.get(k)
                            if existing is True or existing is None:
                                ci[k] = {'include': include_val}
                            elif isinstance(existing, dict) and 'include' in existing:
                                # merge inner include dicts
                                inner = existing['include']
                                for kk, vv in (include_val.items() if isinstance(include_val, dict) else []):
                                    if kk not in inner:
                                        inner[kk] = vv
                                    else:
                                        # prefer richer nested dicts when possible
                                        if isinstance(inner[kk], dict) and isinstance(vv, dict):
                                            inner[kk].setdefault('include', {}).update(vv.get('include', vv))

                # Base include map from the child's own parent relationships.
                # Each relation starts as flat `true`, then gets deepened
                # below if ITS OWN labelField walks a nested relation (e.g.
                # inventory_id's labelField `item.sku` on a goods_receipt_line
                # child) -- a flat `true` only fetches the FK target's own
                # scalar columns, so a labelField segment on the target's own
                # relation renders as undefined at runtime (issue #539).
                # Simple (non-dotted) labelFields are left as flat `true` --
                # same scope _include_entry_for_rel() applies for an
                # independent entity's own getter.
                child_include_map: dict = {r['prop_name'].removesuffix('_id'): True for r in child_rels}
                for r in child_rels:
                    r_label_field = r.get('label_field')
                    r_target = r.get('target')
                    if not r_target or not r_label_field or r_label_field == 'name':
                        continue
                    r_relation_name = r['prop_name'].removesuffix('_id')
                    try:
                        built_r = build_label_expression('item', r_label_field, r_target, schema)
                        nested_r = built_r.get('prisma_include') or {}
                    except ValueError:
                        nested_r = {}
                    if nested_r:
                        # nested_r's keys are the FK TARGET's own relations
                        # (e.g. inventory's `item`/`location`/`bin`) -- they
                        # must nest *under* this relation's own key, not
                        # merge as siblings into child_include_map (whose
                        # keys are the CHILD's own relations, a different
                        # namespace).
                        _merge_into_child(child_include_map, {r_relation_name: {'include': nested_r}})

                # If the parent declared a label_field on this child that walks
                # deeper relations (e.g. 'buyer.user.name'), merge the built
                # prisma include so nested relations are fetched server-side.
                rel_info = c.get('relationship') or {}
                label_field = rel_info.get('label_field') or rel_info.get('labelField')
                target = rel_info.get('target')
                if target and label_field and label_field != 'name':
                    try:
                        built = build_label_expression('item', label_field, target, schema)
                        nested = built.get('prisma_include') or {}
                    except ValueError:
                        nested = {}

                    if nested:
                        _merge_into_child(child_include_map, nested)

                # Render the merged include map into source string
                parts: list[str] = []
                for k, v in child_include_map.items():
                    if v is True:
                        parts.append(f"{k}: true")
                    elif isinstance(v, dict) and 'include' in v:
                        parts.append(f"{k}: {{ include: {{ {render_prisma_include(v['include'])} }} }}")
                    else:
                        parts.append(f"{k}: true")

                child_include_entries.append(f"{prop}: {{ include: {{ {', '.join(parts)} }} }}")

    # An x-bridge child is read through its bridge row: its include entry (built
    # above like any other child's) moves under `<bridge>: { include: ... }`.
    _bridge_child_include: dict[str, str] = {}
    for c in children_raw:
        bv = c.get('bridge_via')
        if not bv:
            continue
        _entry = next(e for e in child_include_entries if e.startswith(f"{c['property_name']}:"))
        child_include_entries.remove(_entry)
        _bridge_child_include[bv['name']] = _entry

    # Include entries for auto-create one-to-one rels with their nested children
    one_to_one_include_entries = []
    for r in auto_create_oto_rels:
        if r['target'] in _bridge_child_include:
            one_to_one_include_entries.append(
                f"{r['relation_name']}: {{ include: {{ {_bridge_child_include[r['target']]} }} }}"
            )
        elif not r['children']:
            one_to_one_include_entries.append(f"{r['relation_name']}: true")
        else:
            nested_parts = []
            for c in r['children']:
                # Exclude back-ref to the one-to-one parent (avoid circular include)
                forward_rels = [cr for cr in c['child_rels'] if cr['target'] != r['target']]
                if forward_rels:
                    sub_parts = []
                    for cr in forward_rels:
                        rel_name = cr['prop_name'].removesuffix('_id')
                        sub_target_def = _raw_def(cr['target'], schema)
                        sub_target_rels = get_parent_relationships(sub_target_def)
                        if sub_target_rels:
                            sub_sub = ', '.join(
                                f"{sr['prop_name'].removesuffix('_id')}: true"
                                for sr in sub_target_rels
                            )
                            sub_parts.append(f"{rel_name}: {{ include: {{ {sub_sub} }} }}")
                        else:
                            sub_parts.append(f"{rel_name}: true")
                    # approval_request always carries approval_histories and approval_flow.preceded_by
                    if c.get('child_name') == 'approval_request':
                        # Inject preceded_by into the approval_flow include
                        for i, part in enumerate(sub_parts):
                            if part.startswith('approval_flow:'):
                                sub_parts[i] = (
                                    "approval_flow: { include: { requestor_role: true, approver_role: true,"
                                    " preceded_by: { select: { id: true } } } }"
                                )
                                break
                        sub_parts.append(
                            "approval_histories: { include: { creator: { select: { id: true, name: true } } },"
                            " orderBy: { created_at: 'asc' } }"
                        )
                    # comment children always carry creator + orderBy (no FK rels defined in schema)
                    if c.get('child_name') == 'comment':
                        _rxn = ", reactions: true" if has_reactions else ""
                        nested_parts.append(
                            f"comments: {{ include: {{ creator: {{ select: {{ id: true, name: true, {_creator_avatar_select} }} }}{_rxn} }},"
                            f" orderBy: {{ created_at: 'asc' }} }}"
                        )
                    elif c.get('child_name') == 'approval_request':
                        # cmd_844 diff_4_2: without this orderBy, PostgreSQL's
                        # heap order (not guaranteed to match created_at
                        # order -- see subtask_844b's CLUSTER-reorder
                        # machine test) decides array order, which
                        # ApprovalSection.tsx relies on to identify "the
                        # current round" (its own round_id grouping assumes
                        # ascending created_at, same as the round_id-scoped
                        # server-side queries' own `orderBy: { created_at:
                        # 'desc' }, take: 1` pattern for the latest round).
                        nested_parts.append(
                            f"{c['property_name']}: {{ include: {{ {', '.join(sub_parts)} }},"
                            f" orderBy: {{ created_at: 'asc' }} }}"
                        )
                    else:
                        nested_parts.append(f"{c['property_name']}: {{ include: {{ {', '.join(sub_parts)} }} }}")
                else:
                    # comment child has no FK rels in schema — emit include + orderBy directly
                    if c.get('child_name') == 'comment':
                        _rxn = ", reactions: true" if has_reactions else ""
                        nested_parts.append(
                            f"comments: {{ include: {{ creator: {{ select: {{ id: true, name: true, {_creator_avatar_select} }} }}{_rxn} }},"
                            f" orderBy: {{ created_at: 'asc' }} }}"
                        )
                    else:
                        nested_parts.append(f"{c['property_name']}: true")
            nested = ', '.join(nested_parts)
            one_to_one_include_entries.append(
                f"{r['relation_name']}: {{ include: {{ {nested} }} }}"
            )

    # Selector OTO rels included simply — they are independent entities with their own pages
    selector_oto_include_entries = [f"{r['relation_name']}: true" for r in selector_oto_rels]

    # Reverse OTO rels included simply (no FK in this model); use relation_name for Prisma key
    reverse_oto_include_entries = [f"{r['relation_name']}: true" for r in reverse_oto_rels]

    # Detail-page parent_rels include: merge labelField path includes (so e.g.
    # lifestyle.checkup with labelField `patient_rel.patient.name` deepens to
    # `checkup: { include: { patient_rel: { include: { patient: true } } } }`)
    # with the legacy `_flatten_m2o_nested` overrides (which surface nested FK
    # labels inside the flatten section). When both are present, the flatten
    # override wins because it carries strictly more nested data; when only one
    # of them is present, that one's include is emitted.
    def _detail_entry_for_rel(rel: dict) -> str:
        rel_name = rel['relation_name']
        flatten_override = _flatten_m2o_nested.get(rel_name)
        if flatten_override:
            return f"{rel_name}: {flatten_override}"
        return _include_entry_for_rel(rel)

    detail_parent_rel_entries  = [_detail_entry_for_rel(r) for r in parent_rels]
    # Selector OTO rels are independent entities, but their labelField may walk
    # into deeper relations too (e.g. lifestyle.checkup_id labelField uses
    # `patient_rel.patient.name`) — apply the same deepening as for m2o.
    detail_selector_oto_entries = [_include_entry_for_rel(r) for r in selector_oto_rels]

    # Per-selector-OTO include rendered for use by getAvailableXxxsForYyy.
    # Without this, `initialAvailableCheckups` (the prop seeding the form's
    # autocomplete) would return checkup rows without `patient_rel.patient`,
    # so the lifestyle picker's options would render with an empty patient
    # name even though `searchCheckupOptions` returns the deeper data.
    for r in selector_oto_rels:
        target = r.get('target', '')
        label_field = r.get('label_field')
        # getAvailableXxxsForYyy (getters.ts.jinja2) returns raw
        # `prisma.{target}.findMany(...)` rows straight to a Client Component
        # prop typed against the generated (Decimal-as-string) interface —
        # unlike search{Parent}Options/relationship_mapping, it never
        # stringified Decimal columns, so a Decimal-bearing OTO selector
        # target (own column, or one reached through an embedded relation
        # via available_include below) hit TS2322 at build time.
        r['available_needs_decimal'] = bool(target) and _entity_decimal_deep(target, schema)
        if not target or not label_field:
            r['available_include'] = ''
            continue
        try:
            built_avail = build_label_expression('item', label_field, target, schema)
        except ValueError:
            r['available_include'] = ''
            continue
        nested = built_avail.get('prisma_include') or {}
        r['available_include'] = render_prisma_include(nested) if nested else ''

    # Direct-attachment FK rels (x-relationship type: direct) only join
    # get{Parent}Detail's include, not the list-page one -- see the
    # include_props_list note above for why. get{Parent}Detail (getters.ts.jinja2)
    # additionally decrypts each relation's encrypted_original_name into a
    # plain display name and strips encrypted_original_name/name_iv before
    # the row reaches FormUpsert/FormView, mirroring the existing
    # has_attachable treatment (cmd_356) -- see direct_attachment_rels in
    # this function's returned context.
    detail_direct_attachment_entries = [f"{r['relation_name']}: true" for r in direct_attachment_rels]

    include_entries_detail = [
        *child_include_entries,
        *detail_parent_rel_entries,
        *one_to_one_include_entries,
        *detail_selector_oto_entries,
        *reverse_oto_include_entries,
        *flatten_non_m2o_include_entries,
        *detail_direct_attachment_entries,
        "creator: { select: { id: true, name: true } }",
        "updater: { select: { id: true, name: true } }",
    ]
    include_props_detail = ', '.join(include_entries_detail)
    creator_filtered_props = copy.deepcopy(filtered_props)
    creator_filtered_props['creator_id'] = {'type': 'string'}

    # detail_select (subtask_892d GAP2): when x-generate.fields restricts this
    # entity (a fields-narrowed Proxy View, e.g. supplier_return_status), the
    # findUnique/findFirst call in get{{Parent}}Detail() must not fetch the
    # full, unrestricted Prisma row -- the function's declared return type is
    # the narrow {{Parent}}Detail interface (context.py's build_entity_context
    # derives its field list from this SAME filtered_props), so an unselected
    # full row leaks whatever columns filter_fields() excluded straight
    # through the `...{{parent_camel}}` spread with their REAL Prisma type
    # (e.g. a DateTime column stays `Date`, not the `string` type context.py
    # assigns that same excluded name via its x-display.table "virtual
    # column" fallback) -- TS2322 (subtask_892d GAP2 report,
    # lib/supplier_return_status/getters.ts(52,3) on `shipped_at`).
    # `creator_id` is force-included even though it is never itself a
    # `fields:` entry (audit columns are Prisma-only, never a JSON-schema
    # property) because context.py unconditionally types it non-optional
    # regardless of `fields:` (parent_fields.append(FieldInfo('creator_id',
    # 'string | null'))) -- omitting it from `select` would make the object
    # literal miss a required property. write_only_field_names is force-
    # included too: it is deliberately computed above (cmd_801) from the
    # FULL, unfiltered model_def properties -- not filtered_props -- because
    # a write-only guard (password, api_key, ...) must strip these columns
    # even when `fields:` already hides them from the view; the strip code
    # (`const { password: _password, ... } = {{ parent_camel }};`) still
    # destructures them unconditionally, so `select` must still fetch them
    # or that destructure hits a column absent from the query result
    # entirely (TS2339 -- caught live against this repo's own `user` entity,
    # which combines `fields:` with two `x-pii: sensitive` columns).
    # include_entries_detail's relation entries (creator/updater/children/
    # parent rels) are folded in verbatim: each is already a self-contained
    # `name: true` / `name: { include: {...} } }` entry, which Prisma
    # accepts nested inside `select` exactly as it does inside `include`.
    # Falls back to the pre-existing unrestricted `include:` block when
    # `fields:` is not declared -- shipment_line_status and every other
    # entity generate byte-identical output to before.
    detail_select = ''
    if gen_cfg.get('fields'):
        # Relation-shaped entries (a bare `$ref`, or a `type: array` of
        # `$ref` items -- e.g. `user`'s own `roles`) are excluded here: they
        # are already covered by include_entries_detail under this SAME key
        # name (child_include_entries above uses the property name
        # verbatim), so adding them again as a bare `{prop}: true` scalar
        # would emit a duplicate object key.
        def _is_relation_placeholder(v) -> bool:
            return isinstance(v, dict) and ('$ref' in v or v.get('type') == 'array')
        _detail_select_scalars = sorted(
            {k for k, v in filtered_props.items() if not _is_relation_placeholder(v)}
            | set(write_only_field_names) | {'id', 'creator_id'}
        )
        detail_select = ', '.join(
            [f'{f}: true' for f in _detail_select_scalars]
            + ([include_props_detail] if include_props_detail else [])
        )

    # decimal_display_columns: consumed by get{{ parent_pascal }}Detail's raw
    # `...{{ parent_camel }}` spread (getters.ts.jinja2) to override each
    # Decimal-backed column with its .toString() form, the same
    # override-after-spread shape already used for the DateTime columns above
    # it. Null-safe: a nullable Decimal column reads back as `null` (not a
    # `Decimal` instance) and must pass through unconverted.
    decimal_display_columns = [k for k in decimal_field_names if k not in _EXCLUDE_FIELDS]

    def _parent_mapping_entry(k: str) -> str:
        if k in decimal_field_names:
            return f"    {k}: {parent_camel}.{k} !== null && {parent_camel}.{k} !== undefined ? {parent_camel}.{k}.toString() : {parent_camel}.{k},"
        return f"    {k}: {parent_camel}.{k},"

    parent_mapping = '\n'.join(
        _parent_mapping_entry(k)
        for k in creator_filtered_props
        if k not in _EXCLUDE_FIELDS
        and k not in write_only_field_names  # cmd_801: list/fetchXxxPage row shape, never credential material
    )

    # relationship_mapping (cmd_711f): a m2o/selector-OTO relation embedded
    # here is a full nested object pulled straight off the Prisma row — if
    # its target carries a Decimal column at any depth (_entity_decimal_deep),
    # wrap it in deepStringifyDecimals() the same way decimal_display_columns
    # does for this entity's own scalar columns, or the raw decimal.js
    # instance reaches the client unconverted (TS2322).
    def _relationship_mapping_entry(r: dict) -> str:
        src = f"{parent_camel}.{r['relation_name']}"
        if _entity_decimal_deep(r['target'], schema):
            return f"    {r['relation_name']}: {src} ? deepStringifyDecimals({src}) : {src},"
        return f"    {r['relation_name']}: {src},"

    relationship_mapping = '\n'.join(
        _relationship_mapping_entry(r)
        for r in parent_rels
    ) + (
        '\n' + '\n'.join(
            _relationship_mapping_entry(r)
            for r in selector_oto_rels
        ) if selector_oto_rels else ''
    )
    relationship_mapping_needs_decimal_helper = any(
        _entity_decimal_deep(r['target'], schema) for r in [*parent_rels, *selector_oto_rels]
    )
    # Note: reverse_oto_rels are NOT in relationship_mapping because they are not included in
    # the list query. They are fetched only in the detail query and auto-spread via { ...entity }.

    # decimal_deep_relations (cmd_711f): embedded relations reachable from
    # get{{ parent_pascal }}Detail's raw `...{{ parent_camel }}` spread whose
    # target carries a Decimal column at any depth — single-object embeds
    # (m2o FK / selector-OTO / auto-create-OTO / reverse-OTO) and to-many
    # child list embeds alike. decimal_display_columns (above) only covers
    # this entity's own scalar columns; this covers the relation-embed case
    # the entity spread otherwise leaves as raw decimal.js instances. See
    # _entity_decimal_deep's docstring for why this must recurse.
    decimal_deep_relations = [
        {'key': r['relation_name'], 'source': r['relation_name'], 'is_list': False}
        for r in [*parent_rels, *selector_oto_rels, *auto_create_oto_rels]
        if _entity_decimal_deep(r['target'], schema) and r['target'] not in _bridge_child_include
    ] + [
        {'key': r['prop_name'], 'source': r['relation_name'], 'is_list': False}
        for r in reverse_oto_rels
        if _entity_decimal_deep(r['target'], schema)
    ] + [
        {'key': c['property_name'], 'source': _child_select(c, 'true')[1].removeprefix('?.'), 'is_list': True}
        for c in children_raw
        if c.get('output_type') != 'comments' and _entity_decimal_deep(c['name'], schema)
    ]
    # x-bridge children are read through the bridge row; the detail object
    # carries them at the top level like any other child, so the form, the
    # REST response and the snapshot see the same shape (Decimal-bearing ones
    # are flattened by decimal_deep_relations above).
    bridge_child_reads = [
        {'key': c['property_name'], 'source': _child_select(c, 'true')[1].removeprefix('?.')}
        for c in children_raw
        if c.get('bridge_via') and not _entity_decimal_deep(c['name'], schema)
    ]
    # The bridge row itself goes out as `{ id }`: its children are already at the
    # top level, and a nested copy would carry raw Decimal values.
    bridge_rel_reads = [
        r['relation_name'] for r in auto_create_oto_rels if r['target'] in _bridge_child_include
    ]
    virtual_mapping = '\n'.join(
        f"    {vc['field_name']}: virtualData.get(String({parent_camel}.id ?? ''))?.{vc['field_name']} ?? '',"
        for vc in virtual_columns
    )
    child_mappings = '\n'.join(
        f"    {c['property_name']}: {parent_camel}.{c['property_name']},"
        for c in children_raw
    )

    # All body fields for API routes. client_prop_infos, not parent_prop_infos:
    # this is destructured straight off the client's request body (cmd_945) —
    # a plain readonly field must never be read from it at all, on POST or PUT.
    all_body_fields_create = ', '.join([
        *(p['prop'] if p['prop'] == p['var_name'] else f"{p['prop']}: {p['var_name']}"
          for p in client_prop_infos),
        *(f"{c['child_var']}_ids" if c['use_connect'] else c['property_name']
          for c in write_ch),
    ])
    # Relation/child-list request-body fields the REST routes accept, for the
    # OpenAPI request schemas (Issue #777 -- previously undocumented).
    api_write_children = [
        {
            'body_key': f"{c['child_var']}_ids" if c['use_connect'] else c['property_name'],
            'use_connect': c['use_connect'],
            'item_props': {} if c['use_connect'] else c['child_prop_defs'],
        }
        for c in write_ch
    ]
    # Null placeholders for flatten rel params (API routes don't edit flatten rels inline)
    _flatten_null_args = ', '.join(
        'null'
        for r in flatten_rels
        if not r['is_m2o'] and any(not f.get('is_fk') for f in r['fields'])
    )
    service_args_for_create = f"actorId, {parent_service_args}" + (
        f", {child_service_args}" if child_service_args else ""
    ) + (f", {_flatten_null_args}" if _flatten_null_args else "")
    service_args_for_update = f"actorId, id, {parent_service_args_update}" + (
        f", {child_service_args_update}" if child_service_args_update else ""
    ) + (f", {_flatten_null_args}" if _flatten_null_args else "")

    # Credential confirmation (Issue #1188): a self-only view of the `user`
    # model that exposes both `password` and `mfa_enabled` (the `setting`
    # view) must not let a REST write change either field on an API key or
    # mobile token alone. The account settings page asks for the current
    # password (to change the password) and a TOTP/recovery code (to turn
    # MFA off); the REST update routes ask for the same proof through
    # confirmCredentialChange() (lib/auth/credential-confirmation.ts), and the
    # service receives the confirmed values instead of the raw request ones.
    # Changing the email address (Issue #1285) needs the current password too.
    _cred_vars = {p['prop']: p['var_name'] for p in client_prop_infos}
    credential_confirmation = (
        is_self_only
        and model == 'user'
        and 'password' in _cred_vars
        and 'mfa_enabled' in _cred_vars
    )
    credential_password_var = _cred_vars.get('password', 'password')
    credential_mfa_var = _cred_vars.get('mfa_enabled', 'mfaEnabled')
    # The email address is an authentication attribute too (Issue #1285): the
    # view exposes it, and changing it needs the current password as well.
    credential_email_var = _cred_vars.get('email')
    if credential_confirmation:
        service_args_for_update = re.sub(
            rf"\b{re.escape(credential_password_var)} \?\? ''",
            '_credential.password',
            service_args_for_update,
        )
        service_args_for_update = re.sub(
            rf"(?<![\w.]){re.escape(credential_mfa_var)}(?!\w)",
            '_credential.mfaEnabled',
            service_args_for_update,
        )
        # Issue #1400: with email verification on, a changed address is stored
        # only once the link sent to it is used; until then the service keeps
        # the current one, which confirmCredentialChange() hands back.
        if credential_email_var:
            service_args_for_update = re.sub(
                rf"(?<![\w.]){re.escape(credential_email_var)}(?![\w:])",
                '_credential.email',
                service_args_for_update,
            )

    # CSV import -> service.ts convergence (cmd_996, Issue #93; widened by
    # cmd_1124 to also cover embedded DataGrid children -- a JSON Schema
    # `required` relation array does not mean the child list must be
    # non-empty, and Prisma accepts an empty array there too, so nothing
    # actually stops an embedded-child entity's import from calling
    # add{{parent_pascal}}/update{{parent_pascal}} with an empty child
    # array/id-list, same as a childless entity always could): the
    # generated import route calls add{{parent_pascal}}/update{{parent_pascal}}
    # -- the same functions REST route.ts / Server Action actions.ts call --
    # instead of writing via a raw tx.model.create/update, so any guard
    # inside validateOnAdd/validateOnUpdate (x-write-locked-values,
    # x-approval, and every hand-written service_validation_custom.ts rule)
    # now applies to CSV import too. A CSV row still cannot express nested
    # child rows, so every write_ch child is passed an empty array/id-list
    # literal on both create and update (import_service_child_args below,
    # consumed by api_import_route.ts.jinja2) -- "import creates/updates
    # the parent row only" is unchanged, only the path it takes changed.
    #
    # Every entity that reaches here (import_eligible true) always converges
    # through add/update{{parent_pascal}} -- there is no remaining
    # unconverged fallback case, so no separate "is the service call
    # feasible" flag is needed; import_eligible alone answers it.

    # Empty array/id-list literal per write_ch child on create, in the same
    # order child_params_for_add/_for_update declare them (write_ch itself)
    # -- `[]` type-checks against either shape (`{childVar}Ids: string[]` or
    # `{childVar}Items: {field_type}[]`) via TypeScript's own contextual
    # typing of a call argument. On update, a CSV row cannot express "these
    # are now this row's children", so the row's current children/relation
    # ids are passed back unchanged (Issue #777) -- an empty literal there
    # would replace them with nothing.
    import_service_child_args = ', '.join('[]' for _ in write_ch)
    import_service_child_args_update = ', '.join(
        _child_current_value_fallback(c, model, 'action.id', None)
        for c in write_ch
    )

    # One expression per add{{parent_pascal}}/update{{parent_pascal}} parent
    # parameter, in client_prop_infos order -- the SAME list and order
    # parent_params_with_types (the signature itself, above) is built from.
    # client_prop_infos, not the full parent_prop_infos: a plain readonly
    # field (x-readonly-fields/x-readonly, e.g. an x-approval-driven status
    # column) is excluded from the service function's own parameter list
    # entirely (see the parent_prop_infos-vs-client_prop_infos comment
    # above) -- using parent_prop_infos here over-supplies an argument
    # add/update{{parent_pascal}} doesn't declare (confirmed against a real
    # consumer schema: asn/goods_receipt_line's status column, TS2554
    # "Expected N arguments, but got N+1").
    #
    # Reads the value off the row's already-merged write object
    # (`action.data`, see api_import_route.ts.jinja2) and casts it from
    # `unknown` to that parameter's real TS type. A cast, not a runtime
    # conversion (e.g. a Date param stays a raw ISO string at runtime) --
    # Prisma's JS client already accepts that shape today via the raw
    # tx.create/update path, so this changes nothing about what a value
    # actually looks like on the wire, only what tsc accepts.
    import_service_parent_args = ', '.join(
        f"(action.data.{p['prop']} as {get_ts_type(p['def'])})"
        for p in client_prop_infos
    )
    flatten_null_args = _flatten_null_args

    # Named constants for x-internal entities (e.g. COMMENT_REACTION_TYPES)
    from generate_types import extract_named_constants
    from generators import reaction_type_ts
    _all_named_constants = extract_named_constants(schema)
    reaction_value_type = reaction_type_ts(schema)

    # Batched groupBy context for getCommentReactions — consumed by service/132b templates
    reaction_batch_query = (
        {
            "fn_name": "getCommentReactions",
            "input": "commentIds: string[]",
            "return_type": "Promise<CommentReactionSummary[]>",
            "strategy": "batched_group_by",
        }
        if comment_children else None
    )

    return dict(
        # Naming
        parent=parent,
        model=model,
        def_key=def_key,
        parent_pascal=parent_pascal,
        parent_camel=parent_camel,
        # Schema / config
        filtered_props=filtered_props,
        write_only_field_names=write_only_field_names,  # cmd_801
        model_def=model_def,
        gen_cfg=gen_cfg,
        can_create=can_create,
        can_update=can_update,
        can_delete=can_delete,
        can_list=can_list,
        can_view=can_view,
        can_api=can_api,
        can_export=can_export,          # cmd_330
        can_invalidate=can_invalidate,
        invalidate_handler=invalidate_handler,
        invalidate_module=invalidate_module,
        # Relationships
        parent_rels=parent_rels,
        parent_rels_raw=parent_rels_raw,
        relationship_targets=relationship_targets,
        should_filter_by_org=should_filter_by_org,
        org_id_client_writable=org_id_client_writable,
        fk_write_checks=fk_write_checks,
        child_fk_check_create=child_fk_check_create,
        child_fk_check_update=child_fk_check_update,
        set_fk_checks=set_fk_checks,
        child_fk_delete_checks=child_fk_delete_checks,
        delete_reference_check=delete_reference_check,
        org_relationship_optional=org_relationship_optional,
        is_self_only=is_self_only,
        self_only_admin_bypass=self_only_admin_bypass,
        filter_values=filter_values,  # cmd_874/subtask_874f
        filter_values_select=filter_values_select,  # cmd_874/subtask_874f
        # CSV export (Phase 1): natural-key columns + FK flatten metadata
        import_key_fields=import_key_fields,
        has_import_key=has_import_key,
        x_relationships_list=x_relationships_list,
        export_uses_format_label_value=export_uses_format_label_value,
        # CSV export (cmd_324 V1): explicit scalar-column allowlist
        export_scalar_fields=export_scalar_fields,
        export_import_key_fields=export_import_key_fields,
        # CSV import (cmd_328 Phase 2)
        import_eligible=import_eligible,
        import_can_create=import_can_create,
        import_can_update=import_can_update,
        import_key_specs=import_key_specs,
        import_fk_specs=import_fk_specs,
        import_uses_format_label_value=import_uses_format_label_value,
        import_unimportable_columns=import_unimportable_columns,
        any_dotted_fk_needs_org_filter=any_dotted_fk_needs_org_filter,
        import_update_fields=import_update_fields,
        import_field_specs=import_field_specs,
        has_assignee_id=has_assignee_id,
        is_audited=is_audited,
        invalidates_permission_cache=model in PERMISSION_CACHE_MODELS,
        invalidates_api_key_cache=model in API_KEY_CACHE_MODELS,
        prunes_api_key_roles=API_KEY_ROLE_PRUNE_MODELS.get(model),
        item_context_select=item_context_select,
        sortable_fields_quoted=sortable_fields_quoted,
        filterable_fields_quoted=filterable_fields_quoted,
        field_kinds_quoted=field_kinds_quoted,
        relation_filter_fields_quoted=relation_filter_fields_quoted,
        # cmd_1198: the same already-computed sort/filter allow-list and
        # per-column kind map, exposed as structured data (not a pre-joined
        # JS-literal string) so generators_openapi.py can build accurate
        # `page`/`pageSize`/`sort`/`f.*` OpenAPI query parameters from the
        # SAME source getters.ts.jinja2 renders from, instead of a second,
        # independently-derived guess that could drift out of sync with it.
        sort_filter_fields=_scalar_props,
        # Issue #901: scalar columns left out of the allow-list for want of an
        # index (generate.py prints them after the entity loop), and the exempt
        # enum/boolean columns searched without one.
        sort_filter_unindexed_fields=sort_filter_unindexed_fields,
        unindexed_search_fields_quoted=unindexed_search_fields_quoted,
        sort_filter_field_kinds=_field_kinds,
        sort_filter_relation_fields=_relation_filter_fields,
        relation_label_parts=relation_label_parts,
        sort_filter_enum_members=_enum_members,
        # Decimal scale per 'decimal'-kind column (DECIMAL_SCALES), structured for the dashboard
        # filter spec (generators.dashboard_filter_spec, Issue #907).
        sort_filter_decimal_scales=_decimal_scales,
        # Internal bridge FK columns (approvable_id, attachable_id, ...): kept in the REST
        # allow-list above, but the Web and mobile list panels never offer them.
        sort_filter_panel_excluded=sorted(get_internal_bridge_fk_prop_names(model_def, schema)),
        enum_members_quoted=enum_members_quoted,
        decimal_scales_quoted=decimal_scales_quoted,
        searchable_text_fields=searchable_text_fields,
        searchable_relation_fields=searchable_relation_fields,
        searchable_integer_fields=searchable_integer_fields,
        searchable_id=searchable_id,
        searchable_fields_display=searchable_fields_display,
        default_search_order_field=default_search_order_field,
        default_search_order_dir=default_search_order_dir,
        self_parent_prop=self_parent_prop,
        # Props
        parent_prop_infos=parent_prop_infos,
        parent_params=parent_params,
        parent_params_with_types=parent_params_with_types,
        parent_data_obj=parent_data_obj,
        parent_data_obj_update=parent_data_obj_update,
        validation_data_obj=validation_data_obj,
        parent_default_props=parent_default_props,
        parent_mapping=parent_mapping,
        relationship_mapping=relationship_mapping,
        decimal_field_names=decimal_field_names,
        decimal_display_columns=decimal_display_columns,
        decimal_deep_relations=decimal_deep_relations,
        bridge_child_reads=bridge_child_reads,
        bridge_rel_reads=bridge_rel_reads,
        relationship_mapping_needs_decimal_helper=relationship_mapping_needs_decimal_helper,
        # Children
        children_raw=children_raw,
        children_data=children_data,
        non_comment_ch=embedded_ch,
        comment_children=comment_children,
        named_constants=_all_named_constants,
        reaction_value_type=reaction_value_type,
        reaction_batch_query=reaction_batch_query,
        bridge_cleanup_rels=bridge_cleanup_rels,
        bridge_pre_delete_select=bridge_pre_delete_select,
        bridge_post_delete_cleanups=bridge_post_delete_cleanups,
        bridge_attachment_cleanup=bridge_attachment_cleanup,
        has_commentable=bool(commentable_rel),
        comment_has_mention=comment_has_mention,
        commentable_rel_name=commentable_rel['relation_name'] if commentable_rel else None,
        has_attachable=bool(attachable_rel and attachable_attachments_prop),
        attachable_rel_name=attachable_rel['relation_name'] if attachable_rel else None,
        attachable_attachments_prop=attachable_attachments_prop,
        attachment_type_ts=attachment_type_ts,
        child_mappings=child_mappings,
        child_form_data_extractions=child_form_data_extractions,
        child_params_for_add=child_params_for_add,
        child_params_for_update=child_params_for_update,
        child_args_for_call=child_args_for_call,
        child_nested_create=child_nested_create,
        child_nested_update=child_nested_update,
        bridge_child_update_code=bridge_child_update_code,
        list_child_attach_callers=list_child_attach_callers,
        list_child_attach_self_fk=list_child_attach_callers.get(parent),
        attach_ancestor_walk_code=(
            _ancestor_walk_code('prisma', model, list_child_attach_callers[parent], 'selfId', 'ancestorIds', '      ').rstrip('\n')
            if parent in list_child_attach_callers else ''
        ),
        child_attach_guard_create=child_attach_guard_create,
        child_attach_guard_update=child_attach_guard_update,
        child_exclusive_create_check=child_exclusive_create_check,
        child_exclusive_update_check=child_exclusive_update_check,
        child_exclusive_imports=child_exclusive_imports,
        child_assignee_notify_create_code=child_assignee_notify_create_code,
        child_assignee_notify_update_code=child_assignee_notify_update_code,
        comment_actions_code=comment_actions_code,
        mention_record_resolver=mention_record_resolver,
        # FormData
        form_data_gets=form_data_gets,
        # Service / snapshots
        snapshot_field_mappings=snapshot_field_mappings,
        snapshot_child_mappings=snapshot_child_mappings,
        snapshot_include_props=snapshot_include_props,
        # Getters
        include_props_list=include_props_list,
        search_include_props_list=search_include_props_list,
        include_props_detail=include_props_detail,
        detail_select=detail_select,
        include_entries_detail=include_entries_detail,
        # Selection targets (page_new / page_edit)
        selection_targets=selection_targets,
        list_child_attach_targets=list_child_attach_targets,
        required_relation_fields=required_relation_fields,
        fk_preservation_update_code=fk_preservation_update_code,
        # API routes
        all_body_fields_create=all_body_fields_create,
        service_args_for_create=service_args_for_create,
        service_args_for_update=service_args_for_update,
        credential_confirmation=credential_confirmation,
        credential_password_var=credential_password_var,
        credential_mfa_var=credential_mfa_var,
        credential_email_var=credential_email_var,
        # CSV import -> service.ts convergence (cmd_996, Issue #93; cmd_1124)
        import_service_parent_args=import_service_parent_args,
        import_service_child_args=import_service_child_args,
        import_service_child_args_update=import_service_child_args_update,
        api_write_children=api_write_children,
        flatten_null_args=flatten_null_args,
        # Field categories (FormUpsert / FormView)
        field_categories=field_categories,
        entity_select_options=_get_entity_options(schema),
        # Reservation
        reservation_config=reservation_config,
        reservation=reservation_config,
        # Split (cmd_296)
        is_splittable=is_splittable,
        split_config=split_config,
        # Chart
        chart_cfg=chart_cfg,
        has_chart=has_chart,
        xdisplay=xdisplay,
        xdisplay_table=xdisplay_table_raw,
        # Virtual columns: fields in x-display.table but not in properties.
        virtual_columns=virtual_columns,
        non_creator_virtual_columns=virtual_columns,
        virtual_mapping=virtual_mapping,
        # One-to-one outbound FK rels
        one_to_one_rels=auto_create_oto_rels,      # auto-create OTO only (for types/service templates)
        selector_oto_rels=selector_oto_rels,        # selector OTO (autocomplete UI, filtered getters)
        direct_attachment_rels=direct_attachment_rels,  # x-relationship type:direct FK -> attachment (cmd_788)
        reverse_oto_rels=reverse_oto_rels,          # reverse OTO: FK in target pointing back to this model
        flatten_rels=flatten_rels,                  # flatten rels: shown as accordion in detail view
        flatten_m2o_fk_props=flatten_m2o_fk_props, # FK prop names in parent for m2o flatten rels
        one_to_one_pre_creates=one_to_one_pre_creates,
        one_to_one_fk_data_lines=one_to_one_fk_data_lines,  # cmd_614: also consumed by api_import_route's commit-time create
        one_to_one_spread=one_to_one_spread,
        one_to_one_include=one_to_one_include,
        # Page list / view / edit custom components (entity-level, plural).
        entity_custom_components=entity_custom_components,
        entity_view_components=entity_view_components,
        entity_edit_components=entity_edit_components,
        # x-version-of: set on the version entity (None otherwise); getters.ts adds the
        # history/diff read functions behind the entity's own permission + org filter.
        version_of=version_of_for(def_key, schema),
        # Helpers exposed for templates
        to_camel_case=to_camel_case,
        to_pascal_case=to_pascal_case,
        to_pascal_case_from_var=to_pascal_case_from_var,
        to_title_case=to_title_case,
        safe_var_name=safe_var_name,
        singularize=singularize,
        get_ts_type=get_ts_type,
        has_string_labels=_has_string_labels,
        int_enum_option=_int_enum_option,
        normalize_kind=_normalize_kind,
        is_date_field=_is_date_field,
        get_actual_type=_get_actual_type,
        is_nullable=_is_nullable,
        # Read-only fields: explicit schema annotations (x-readonly / x-readonly-fields).
        readonly_fields=readonly_fields,
        readonly_fields_api=readonly_fields_api,
        readonly_fields_api_select=readonly_fields_api_select,
        readonly_fields_create_reject=readonly_fields_create_reject,
        # Value-level lockdown: fields that carry at least one system-only
        # value (x-approval set_fields and/or x-write-locked-values union),
        # and per-field the locked values themselves. Empty dict/list when
        # the entity declares neither (unprotected).
        write_locked_values=write_locked_values,
        write_locked_fields=write_locked_fields,
        write_locked_values_select=write_locked_values_select,
        # x-exclusive-parents: every listed parent's structural FK column when
        # this entity declares the key (empty otherwise). The exactly-one-owner
        # check counts this full set.
        exclusive_parent_columns=_exclusive_parent_all_columns(model, schema),
        # x-server-value: server-computed field values (cmd_556/cmd_565).
        server_value_fields=server_value_fields,
        server_value_override_fields=server_value_override_fields,
        server_value_pre_create_code=server_value_pre_create_code,
        server_value_data_lines=server_value_data_lines,
        server_value_overrides_build_code=server_value_overrides_build_code,
        # Mention fields: x-mention: true annotations. Phase 2 templates use this list.
        mention_fields=mention_fields,
        # GDPR mode: model-level and field-level x-gdpr-mode annotations.
        model_gdpr_mode=model_gdpr_mode,
        gdpr_mode_fields=gdpr_mode_fields,
        # x-state-machines (Issue #696, Stage 1 PR1/PR2b): field names on
        # this model governed by a state-transition pointer entry, their
        # parsed diagram contents, and (where applicable) the x-approval
        # AND-composition edge set -- see the state_machine_fields/
        # state_machine_diagrams/state_machine_approval_edges comments
        # above. Consumed by service.ts.jinja2/service_validation.ts.jinja2
        # (transition{{Field}}()/assertTransitionAllowed{{Field}}()
        # codegen).
        state_machine_fields=state_machine_fields,
        state_machine_field_list=state_machine_field_list,
        state_machine_diagrams=state_machine_diagrams,
        state_machine_approval_edges=state_machine_approval_edges,
        state_machine_transitions=state_machine_transitions,
        # is_approvable / approval_config (cmd_1154): see the derivation
        # comment above -- entity-level, static fact of whether x-approval
        # governs this entity, and the flow's static shape.
        is_approvable=is_approvable,
        approval_config=approval_config,
        # x-create-inline: some many-to-one field offers to create a record of
        # THIS entity in place. This entity then gets the dialog component and
        # the return-id mode of its save action. validate.py has already
        # rejected targets that cannot safely be created that way.
        is_inline_create_target=parent in get_inline_create_targets(schema),
    )
