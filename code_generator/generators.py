"""
generators.py — Per-generator context extension functions.

Each function takes the base context dict (from build_context) and returns
an extended dict with the generator-specific computed strings that templates
need.  This keeps complex Python logic out of Jinja2.
"""

import json
import re

from helpers.naming import (
    to_camel_case, to_pascal_case, to_pascal_case_from_var, to_title_case,
    safe_var_name, singularize,
)
from helpers.timezones import TIMEZONE_ENUM_NAMESPACE
from helpers.type_mapping import get_ts_type
from helpers.schema_helpers import (
    get_parent_relationships,
    get_parent_fk_props,
    resolve_parent_fk_props,
    find_fk_derivation_path,
    get_detail_properties,
    get_approval_lines_props,
    resolve_ledger_domain,
    get_entity_properties,
    get_write_only_field_names,
    get_self_only_flags,
    resolve_set_fields,
    resolve_approval_submit_on,
    derive_post_decision_freeze_values,
)
from keys import x_approval as approval_key
from version_of import version_of_for, version_of_identity_for
from build_context import get_uri_kind, _exclusive_parent_all_columns, relation_filter_entry


def _raw_def(entity_name: str, schema: dict) -> dict:
    """Resolve a bare/view model name to its raw entity dict — scalar/FK
    properties, x-gdpr-mode, x-display etc. all live on the raw
    ('__'-prefixed) entity, not the view. Falls back to the bare view for
    entities with no raw counterpart (e.g. 'setting', which proxies the
    'user' view instead of having its own raw twin).

    NOTE: `x-readonly-fields` is NOT among these (cmd_874 subtask_874d) —
    it lives on the view entity itself. This module never reads it
    directly; it consumes the already-view-scoped `readonly_fields` /
    `readonly_fields_create_reject` build_context.py computes.
    """
    defs = schema.get('definitions', {})
    return defs.get(f'__{entity_name}', {}) or defs.get(entity_name, {})
from helpers.label_field import (
    build_label_expression,
    first_label_format,
    first_label_path,
    label_parts,
)


def target_has_view_page(target: str, schema: dict) -> bool:
    """True when `target` is generated with a detail (view) page of its own.

    Mirrors how generate_types.extract_entities() decides an entity exists: not
    `x-internal`, an `x-generate` block (on the view, or on the raw twin), and at
    least one core flag that is not False. The page itself is gated by
    `x-generate.view`. A record without such a page (an embedded child, bridge
    internals, an attachment) gets no link from a related list.
    """
    defs = schema.get('definitions', {})
    view = defs.get(target, {}) or {}
    raw = defs.get(f'__{target}', {}) or {}
    if view.get('x-internal') or raw.get('x-internal'):
        return False
    gen = view.get('x-generate') or raw.get('x-generate')
    if not isinstance(gen, dict) or not gen:
        return False
    if all(gen.get(flag) is False for flag in ('list', 'view', 'new', 'edit', 'delete', 'api')):
        return False
    return gen.get('view', True) is not False


def record_href_line(target: str, schema: dict | None, row_var: str, indent: str, guard_id: bool = False) -> str:
    """The `href:` property line of a related-list item, or '' when `target` has no view page.

    The link is unconditional, exactly like the single-FK reference field
    (AppFieldRelation): a reader without permission to view the record lands on
    the target page's own 403.
    """
    if not target or not target_has_view_page(target, schema or {}):
        return ''
    link = f"`/{target}/view/${{{row_var}.id}}`"
    if guard_id:
        link = f"{row_var}.id ? {link} : undefined"
    return f"{indent}href: {link},\n"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _get_actual_type(defn: dict) -> str | None:
    t = defn.get('type')
    return next((x for x in t if x != 'null'), None) if isinstance(t, list) else t


def _is_nullable(defn: dict) -> bool:
    t = defn.get('type')
    return isinstance(t, list) and 'null' in t


def _enum_value_literal(defn: dict, label) -> str:
    """Return the TS literal for an enum `label` of property `defn`.

    Integer/number enums persist the ordinal index, so a string label like
    'reserved' is emitted as its position in the enum list (e.g. 0). Numeric
    labels pass through unchanged. String enums (or non-enum fields) keep the
    quoted string. This mirrors the value Prisma stores so generated code
    typechecks against the client.
    """
    if isinstance(label, bool):
        return 'true' if label else 'false'
    actual = _get_actual_type(defn or {})
    enum_vals = (defn or {}).get('enum')
    if actual in ('integer', 'number') and isinstance(enum_vals, list):
        if isinstance(label, (int, float)):
            return str(int(label))
        s = str(label)
        if s.lstrip('-').isdigit():
            return s
        if s in enum_vals:
            return str(enum_vals.index(s))
        return '0'  # unknown label for an int enum — keep numeric so it compiles
    if isinstance(label, (int, float)):
        return str(int(label))
    return f"'{label}'"


def _status_prop_defn(schema: dict | None, entity: str, field: str) -> dict:
    """Look up the property definition for <entity>.<field> (empty dict if absent)."""
    if not schema:
        return {}
    return (_raw_def(entity, schema).get('properties', {}) or {}).get(field) or {}


def _has_string_labels(enum_values) -> bool:
    return any(isinstance(v, str) and not str(v).lstrip('-').isdigit() for v in (enum_values or []))


def _native_enum_ns(prop: dict) -> str | None:
    """i18n namespace for a nativeEnum (`_prisma_native_enum_type`) field:
    x-enum-namespace if set, else the Prisma enum block name itself."""
    native_type = prop.get('_prisma_native_enum_type')
    if not native_type:
        return None
    return prop.get('x-enum-namespace') or native_type


def _native_enum_key(v) -> str:
    """camelCase message key for a nativeEnum value. Prisma enum members are
    PascalCase (e.g. 'TerminalRejected'), so this lowercases only the first
    character, mirroring the existing x-enum-namespace int-enum convention."""
    s = str(v)
    return s[0].lower() + s[1:] if s else s


def _int_enum_option(v, i: int, disabled: bool = False) -> str:
    _suffix = ', disabled: true' if disabled else ''
    if isinstance(v, (int, float)):
        return f"{{ value: {int(v)}, label: '{v}'{_suffix} }}"
    try:
        float(str(v))
        return f"{{ value: {v}, label: '{v}'{_suffix} }}"
    except ValueError:
        return f"{{ value: {i}, label: '{v}'{_suffix} }}"


def _ui_width_cols(prop: dict) -> int | None:
    """x-ui.width as 12-column grid units, or None when unset / not numeric.
    Shared by FormUpsert and FormView so both pages size a field the same."""
    val = ((prop or {}).get('x-ui') or {}).get('width')
    if val is None or not isinstance(val, (int, float)):
        return None
    return int(val)


def _maybe_box_wrap(jsx: str, cols: int | None) -> str:
    """Wrap a field's JSX in <AppFormFieldWrapper cols={N}> when x-ui.width is set."""
    if not cols:
        return jsx
    reindented = '\n'.join('  ' + line if line.strip() else line for line in jsx.splitlines())
    return (
        f"      <AppFormFieldWrapper cols={{{cols}}}>\n"
        f"{reindented}\n"
        f"      </AppFormFieldWrapper>"
    )


def _ui_text_rows(field_name: str, prop: dict) -> int | None:
    """Row count for a multi-line text field, or None for a single-line one.
    Mirrors FormUpsert: x-ui.rows wins; otherwise `description` and
    x-mention fields default to 4 rows; every other string is single-line."""
    _rows = ((prop or {}).get('x-ui') or {}).get('rows')
    if _rows is not None:
        return int(_rows)
    if field_name == 'description' or (prop or {}).get('x-mention') is True:
        return 4
    return None


def _readonly_display_field(
    p: str,
    filtered_props: dict,
    rel_by_prop: dict,
    schema: dict | None,
    seen_ns: set,
    indent: str = "      ",
    direct_attachment_by_prop: dict | None = None,
) -> dict:
    """Build the read-only display JSX for property `p`, dispatching on its
    relation/type exactly like FormView renders every one of its fields
    (FormView is always read-only). Shared by form_view_context (every
    field) and form_upsert_context (x-readonly-fields, edit mode only) so
    the two render identically and can never drift apart (cmd_642:
    FormUpsert used to hand-roll a type-blind `String(src.field)` TextField
    for every readonly field regardless of type — for a FK this showed the
    raw id with a nonexistent i18n key instead of the resolved labelField
    value, and for enum fields it showed the raw untranslated code).

    Returns a dict: jsx, ns_hooks (list[str]), opt_setups (list[str]),
    uses_format_label_value (bool), use_dayjs (bool). `seen_ns` is mutated
    to dedupe `useTranslations` hooks — pass the same set across every field
    rendered into one file.

    `direct_attachment_by_prop` (cmd_788): prop_name -> {relation_name} for
    fields declaring x-relationship type:direct. form_view_context's own
    per-category loops never reach this branch (direct_attachment_flds is
    rendered directly there, before this function is even called for those
    fields) — this only matters for form_upsert_context's x-readonly-fields
    loop, which calls this function generically for any field regardless of
    category.
    """
    result = {
        'jsx': '', 'ns_hooks': [], 'opt_setups': [],
        'uses_format_label_value': False, 'use_dayjs': False,
        'uses_decimal_format': False,
    }
    fk = to_camel_case(p)

    _dar = (direct_attachment_by_prop or {}).get(p)
    if _dar:
        rel_name = _dar['relation_name']
        _dar_fk = to_camel_case(rel_name)
        result['jsx'] = (
            f"{indent}<SingleAttachmentDisplay\n"
            f"{indent}  url={{src.{rel_name}?.path ?? null}}\n"
            f"{indent}  name={{src.{rel_name}?.name ?? null}}\n"
            f"{indent}  kind={{src.{rel_name}?.type ?? 'file'}}\n"
            f"{indent}  alt={{tf('{_dar_fk}')}}\n"
            f"{indent}/>"
        )
        return result

    rel = rel_by_prop.get(p)

    if rel:
        label_f       = rel.get('label_field', 'name')
        label_fk      = fk.removesuffix('Id')
        rel_name      = rel.get('relation_name', p.removesuffix('_id'))
        target        = rel.get('target', p.removesuffix('_id'))
        is_oto        = rel.get('is_selector_oto', False)
        # For selector OTO, the FK prop is excluded from src type; use relation?.id instead
        fk_id_expr    = f"src.{rel_name}?.id" if is_oto else f"src.{p}"
        built = build_label_expression(f"src.{rel_name}", label_f, target, schema or {})
        if built['has_format']:
            result['uses_format_label_value'] = True
        rel_value_expr = built['expression']
        # For non-selector m2o, allow falling back to the raw FK value when
        # the relation row failed to include — preserves the historical
        # behaviour where empty labels still show *something* identifying.
        value_expr = rel_value_expr if is_oto else f"({rel_value_expr}) || src.{p} || ''"
        result['jsx'] = (
            f"{indent}<AppFieldRelation\n"
            f"{indent}  label={{tf('{label_fk}')}}\n"
            f"{indent}  value={{{value_expr}}}\n"
            f"{indent}  href={{{fk_id_expr} ? `/{target}/view/${{{fk_id_expr}}}` : null}}\n"
            f"{indent}  readOnly\n"
            f"{indent}/>"
        )
        return result

    prop = filtered_props.get(p, {}) or {}
    actual = _get_actual_type(prop)
    fmt = prop.get('format')
    enum_vals = prop.get('enum')

    if actual == 'string' and fmt in ('date', 'date-time', 'time'):
        show_time_attr = '' if fmt in ('date-time', 'time') else ' show_time={false}'
        show_date_attr = ' show_date={false}' if fmt == 'time' else ''
        if fmt == 'date':
            result['use_dayjs'] = True
            # Convert UTC midnight ISO string to local midnight Date so dayjs() shows the
            # correct calendar date in all timezones. 'T00:00:00' without tz suffix = local.
            date_time_expr = f"{{src.{p} ? dayjs(new Date(src.{p}).toISOString().slice(0, 10) + 'T00:00:00').toDate() : null}}"
        else:
            date_time_expr = f"{{src.{p}}}"
        result['jsx'] = (
            f"{indent}<DateTimeWrapper label={{tf('{fk}')}} date_time={date_time_expr}"
            f"{show_time_attr}{show_date_attr} readOnly />"
        )
        return result

    if actual == 'string' and fmt == 'uri':
        _kind = get_uri_kind(prop)
        if _kind == 'link':
            result['jsx'] = f"{indent}<AppFieldExternalLink label={{tf('{fk}')}} href={{src.{p}}} />"
        elif _kind == 'file':
            result['jsx'] = f"{indent}<SingleAttachmentDisplay url={{src.{p}}} kind=\"file\" alt={{tf('{fk}')}} />"
        else:
            result['jsx'] = f"{indent}<ImageDisplay url={{src.{p}}} alt={{tf('{fk}')}} />"
        return result

    if actual == 'boolean':
        result['jsx'] = (
            f"{indent}<AppFieldBoolean\n{indent}  label={{tf('{fk}')}}\n"
            f"{indent}  checked={{Boolean(src.{p})}}\n{indent}  readOnly\n{indent}/>"
        )
        return result

    if actual in ('integer', 'number') and isinstance(enum_vals, list):
        state_name = f"{safe_var_name(p)}Options"
        ns = prop.get('x-enum-namespace')
        if ns:
            if ns not in seen_ns:
                seen_ns.add(ns)
                result['ns_hooks'].append(f"  const t{ns} = useTranslations('{ns}');")
            opts = ', '.join(
                (f"{{ value: {(v if isinstance(v, (int, float)) else (i if not str(v).lstrip('-').isdigit() else int(v)))}, "
                 f"label: t{ns}('{(v.lower()[0]+v[1:] if isinstance(v, str) and not str(v).lstrip('-').isdigit() else str(v))}') }}")
                for i, v in enumerate(enum_vals)
            )
        else:
            opts = ', '.join(_int_enum_option(v, i) for i, v in enumerate(enum_vals))
        result['opt_setups'].append(f"  const {state_name} = [{opts}];")
        result['jsx'] = (
            f"{indent}<AppFieldText\n{indent}  label={{tf('{fk}')}}\n"
            f"{indent}  value={{{state_name}.find(o => o.value === src.{p})?.label ?? ''}}\n"
            f"{indent}  readOnly\n{indent}/>"
        )
        return result

    if actual == 'string' and isinstance(enum_vals, list) and _native_enum_ns(prop):
        ns = _native_enum_ns(prop)
        state_name = f"{safe_var_name(p)}Options"
        if ns not in seen_ns:
            seen_ns.add(ns)
            result['ns_hooks'].append(f"  const t{ns} = useTranslations('{ns}');")
        opts = ', '.join(f"{{ value: '{v}', label: t{ns}('{_native_enum_key(v)}') }}" for v in enum_vals)
        result['opt_setups'].append(f"  const {state_name} = [{opts}];")
        result['jsx'] = (
            f"{indent}<AppFieldText\n{indent}  label={{tf('{fk}')}}\n"
            f"{indent}  value={{{state_name}.find(o => o.value === src.{p})?.label ?? ''}}\n"
            f"{indent}  readOnly\n{indent}/>"
        )
        return result

    decimal_scale = prop.get('x-decimal-scale')
    if actual == 'string' and decimal_scale is not None:
        result['uses_decimal_format'] = True
        result['jsx'] = (
            f"{indent}<AppFieldText\n{indent}  label={{tf('{fk}')}}\n"
            f"{indent}  value={{formatDecimalDisplay(src.{p}, {int(decimal_scale)})}}\n"
            f"{indent}  readOnly\n{indent}/>"
        )
        return result

    fallback_op = '??' if actual in ('integer', 'number') else '||'
    # x-ui.rows (and the description / x-mention 4-row default) make a
    # string field multi-line here exactly as FormUpsert does for the input.
    _rows = _ui_text_rows(p, prop) if actual == 'string' else None
    _rows_attrs = f"{indent}  multiline\n{indent}  rows={{{_rows}}}\n" if _rows else ''
    result['jsx'] = (
        f"{indent}<AppFieldText\n{indent}  label={{tf('{fk}')}}\n"
        f"{indent}  value={{src.{p} {fallback_op} ''}}\n"
        f"{_rows_attrs}"
        f"{indent}  readOnly\n{indent}/>"
    )
    return result


# ---------------------------------------------------------------------------
# chart getters / page_chart
# ---------------------------------------------------------------------------

# The label of the `creator` / `updater` audit relations: `user.name` (prisma-schema-conventions.md).
_USER_NAME_PART = {'path': 'name', 'kind': 'string'}

_EMPTY_DASHBOARD_FILTER = {
    'fields': [], 'allowed': [], 'kinds': {}, 'relations': {}, 'enum_members': {}, 'decimal_scales': {},
}


def build_dashboard_catalog(schema: dict, filter_specs: dict | None = None) -> list[dict]:
    """Catalog of dashboardable entities + their groupable fields.

    An entity is dashboardable when its base definition declares
    `x-display.dashboard: true`. A field is groupable when it is one of:
      - a many-to-one FK (each FK value becomes a series, labelled via
        the relationship's labelField on the target);
      - an integer or string with an `enum` (each enum label is a category —
        covers both legacy int-enum and Prisma nativeEnum string fields);
      - a boolean (Yes / No);
      - an integer or number without enum (numeric filter range);
      - a string with format 'date' or 'date-time' (datetime range filter);
      - the audit timestamps `created_at` / `updated_at` (date-time). `id` stays excluded.

    Each entry also lists its **value fields** (`value_fields`, Issue #1473): what a widget with
    `aggregate: sum` may add up. A value field is an integer or number without enum (kind `number`)
    or a Decimal column (`_prisma_decimal_type`, kind `decimal`); a foreign key never is.

    `filter_specs` maps an entity name to its `dashboard_filter_spec()` (built from the per-entity
    context in generate.py); it becomes the entry's `filter`.

    Entities with no groupable field are dropped — there is nothing
    meaningful to chart, and exposing them would surface an empty picker.
    """
    from helpers.naming import to_title_case
    catalog = []
    for entity_name, defn in schema['definitions'].items():
        if not entity_name.startswith('__') or entity_name.endswith('_input'):
            continue
        entity_name = entity_name[2:]
        xdisplay = defn.get('x-display') or {}
        if not (isinstance(xdisplay, dict) and xdisplay.get('dashboard')):
            continue
        groupable = []
        value_fields = []
        for prop_name, prop in (defn.get('properties') or {}).items():
            if prop_name in ('id', 'created_at', 'updated_at'):
                continue
            rel = prop.get('x-relationship') or {}
            value_kind = _dashboard_value_kind(prop)
            if value_kind and not rel:
                value_fields.append({'name': prop_name, 'label': to_title_case(prop_name), 'kind': value_kind})
            if rel.get('type') == 'many-to-one' and rel.get('target'):
                stem = prop_name[:-3] if prop_name.endswith('_id') else prop_name
                groupable.append({
                    'name': prop_name,
                    'label': to_title_case(stem),
                    'kind': 'fk',
                    'fk_target': rel['target'],
                    # One part per labelField path (a dotted path, or a list of paths: Issue #1450, #1464);
                    # the aggregate composes the category label from them as the list does.
                    'fk_label_parts': label_parts(rel.get('labelField'), rel['target'], schema),
                })
                continue
            actual = _get_actual_type(prop)
            if actual == 'boolean':
                groupable.append({
                    'name': prop_name,
                    'label': to_title_case(prop_name),
                    'kind': 'boolean',
                })
            elif actual in ('integer', 'string') and isinstance(prop.get('enum'), list):
                groupable.append({
                    'name': prop_name,
                    'label': to_title_case(prop_name),
                    'kind': 'enum',
                    'enum_values': [str(v) for v in prop['enum']],
                    # i18n section holding the translated option labels (same one lists and forms use), if any.
                    'enum_namespace': _native_enum_ns(prop) or prop.get('x-enum-namespace'),
                })
            elif actual in ('integer', 'number') and not isinstance(prop.get('enum'), list):
                groupable.append({
                    'name': prop_name,
                    'label': to_title_case(prop_name),
                    'kind': 'number',
                })
            elif actual == 'string' and prop.get('format') in ('date', 'date-time'):
                groupable.append({
                    'name': prop_name,
                    'label': to_title_case(prop_name),
                    'kind': 'datetime',
                    'datetime_format': prop['format'],
                })
        # created_at/updated_at/creator_id/updater_id are Prisma-only audit fields (not in
        # json_schema.yaml), so they must be appended explicitly for all dashboardable entities.
        # The timestamps are date-time fields: they can be time-bucketed in a selectable time zone.
        groupable.extend([
            {'name': 'creator_id', 'label': 'Creator', 'kind': 'fk', 'fk_target': 'user', 'fk_label_parts': [_USER_NAME_PART]},
            {'name': 'updater_id', 'label': 'Updater', 'kind': 'fk', 'fk_target': 'user', 'fk_label_parts': [_USER_NAME_PART]},
            {'name': 'created_at', 'label': 'Created At', 'kind': 'datetime', 'datetime_format': 'date-time'},
            {'name': 'updated_at', 'label': 'Updated At', 'kind': 'datetime', 'datetime_format': 'date-time'},
        ])
        if not groupable:
            continue
        catalog.append({
            'name': entity_name,
            'label': to_title_case(entity_name),
            'groupable_fields': groupable,
            'value_fields': value_fields,
            # What a widget may filter by (dashboard_filter_spec); an entity the per-entity loop did not
            # generate has no list allow-list, so nothing is filterable.
            'filter': (filter_specs or {}).get(entity_name) or _EMPTY_DASHBOARD_FILTER,
        })
    return catalog


def _dashboard_value_kind(prop: dict) -> str | None:
    """The kind of a field a dashboard widget can sum (Issue #1473), or None.

    `decimal` for a Decimal column (a string in the JSON schema, marked `_prisma_decimal_type`),
    `number` for an integer or number without `enum`. Everything else (text, enums, dates,
    booleans, Json) cannot be added up.
    """
    if prop.get('_prisma_decimal_type'):
        return 'decimal'
    if _get_actual_type(prop) in ('integer', 'number') and not isinstance(prop.get('enum'), list):
        return 'number'
    return None


def _label_paths_of(label_field) -> list[str]:
    if isinstance(label_field, list):
        return [str(p) for p in label_field if p] or ['name']
    return [label_field] if isinstance(label_field, str) and label_field else ['name']


def dashboard_filter_spec(ctx: dict) -> dict:
    """What a dashboard widget may filter its data source by (Issue #907).

    The same allow-list, column kinds, relation display columns, enum members and decimal scales
    the entity's REST list hands to `buildFilter` (`sort_filter_*` of build_context), so a widget
    condition is checked and converted by the list's own code. Two additions over the list:

    - `fields` (what the widget editor's filter panel offers) includes the date columns, which the
      list panel only sorts by; a widget filters them by a From / To day range. A `format: time`
      column (a time of day) is left out: a day range means nothing for it.
    - `relations` adds every many-to-one / one-to-one foreign key, whether or not `x-display.table`
      shows it, and the `creator` / `updater` relations (labelled by `user.name`,
      prisma-schema-conventions.md), so any reference the catalog offers can be filtered by its
      label: one column, a dotted path of to-one relations (`test_plan.name`, Issue #1459) or a list
      of such paths (Issue #1464). build_context's `relation_label_parts` holds the filterable ones
      (checked against schema.prisma, `_relation_label_parts`). Each value is the list's own
      `RelationFilter` entry (`{field}` or `{parts}`, build_context.relation_filter_entry).
    """
    kinds: dict = ctx.get('sort_filter_field_kinds') or {}
    enum_members: dict = ctx.get('sort_filter_enum_members') or {}
    props: dict = ctx.get('filtered_props') or {}
    rels = list(ctx.get('parent_rels_raw', [])) + list(ctx.get('selector_oto_rels', []))
    fk_columns = {r['prop_name'] for r in rels}
    skipped = fk_columns | _LIST_QUERY_ID_COLUMNS | set(ctx.get('sort_filter_panel_excluded') or [])
    allowed = list(ctx.get('sort_filter_fields') or [])

    fields: list[dict] = []
    for column in allowed:
        if column in skipped:
            continue
        kind = _LIST_QUERY_KINDS.get(kinds.get(column, 'string'), 'text')
        prop = props.get(column) or {}
        entry: dict = {'key': column, 'label': to_title_case(column), 'kind': kind}
        if kind == 'date':
            fmt = prop.get('format') or ('date-time' if column in ('created_at', 'updated_at') else None)
            if fmt not in ('date', 'date-time'):
                continue
            entry['date_format'] = fmt
        if kind == 'enum':
            entry['options'] = [str(v) for v in enum_members.get(column, [])]
            namespace = _native_enum_ns(prop) or prop.get('x-enum-namespace')
            if namespace:
                entry['enum_namespace'] = namespace
        fields.append(entry)

    relation_parts: dict[str, list] = {name: parts for name, parts in (ctx.get('sort_filter_relation_fields') or [])}
    label_parts_by_rel = ctx.get('relation_label_parts')
    if label_parts_by_rel is None:
        # A hand-built context (unit test) without build_context's checked parts.
        label_parts_by_rel = {
            r['prop_name'][:-3]: [{'path': p, 'kind': 'string'} for p in _label_paths_of(r.get('label_field'))]
            for r in rels if r['prop_name'].endswith('_id')
        }
    for name, parts in label_parts_by_rel.items():
        relation_parts.setdefault(name, parts)
    relation_parts.setdefault('creator', [_USER_NAME_PART])
    relation_parts.setdefault('updater', [_USER_NAME_PART])
    relations = {name: relation_filter_entry(parts) for name, parts in relation_parts.items()}
    for name in relations:
        fields.append({'key': name, 'label': to_title_case(name), 'kind': 'text', 'relation': True})

    return {
        'fields': fields,
        'allowed': allowed,
        'kinds': {c: kinds.get(c, 'string') for c in allowed},
        'relations': relations,
        'enum_members': {c: [str(v) for v in vals] for c, vals in enum_members.items()},
        'decimal_scales': dict(ctx.get('sort_filter_decimal_scales') or {}),
    }


def build_attachable_owners(schema: dict) -> list[dict]:
    """Entities that own the polymorphic `attachable` bridge.

    The attachable bridge is shared storage — any base entity that declares
    an `attachable_id` field with `x-relationship.target: attachable`
    becomes an owner. The generator templates lib/attachment/actions.ts
    (creator check + revalidate paths) need this list at runtime so each
    owner contributes a branch to the `select` clause and a path-revalidate
    call.

    Returns owner descriptors keyed on the Prisma model name (the back
    reference on `attachable`, e.g. `attachable.resource`), plus
    `has_assignee` (whether the owner declares an `assignee_id` property) so
    the template can select it for item-level permission resolution. Entries
    are sorted by name for deterministic generator output.
    """
    owners = []
    seen = set()
    for entity_name, defn in (schema.get('definitions') or {}).items():
        # View / input variants aren't owners — only the raw entity holds
        # the FK field. Walking the raw entities is enough.
        if not entity_name.startswith('__') or entity_name.endswith('_input'):
            continue
        entity_name = entity_name[2:]
        if entity_name in seen:
            continue
        properties = defn.get('properties') or {}
        for prop_name, prop in properties.items():
            if prop_name != 'attachable_id':
                continue
            rel = prop.get('x-relationship') or {}
            if rel.get('type') != 'one-to-one_bridge':
                continue
            if rel.get('target') != 'attachable':
                continue
            owners.append({'name': entity_name, 'has_assignee': 'assignee_id' in properties})
            seen.add(entity_name)
            break
    owners.sort(key=lambda o: o['name'])
    return owners


def attachment_type_ts(schema: dict) -> str:
    """TS type for the `type` param of lib/attachment/bridge_actions.ts's
    setAttachmentsForBridge(). Mirrors attachment.type's actual field type
    (plain `number` by default, or the nativeEnum literal union once
    attachment.type has been migrated to a Prisma enum) so the hand-off
    from the generic bridge action to `prisma.attachment.create/findMany`
    type-checks without a cast.

    Uses _raw_def(), not a bare `schema['definitions']['attachment']`
    lookup (subtask_769d): once `attachment` is independently generated
    (x-generate, needed for the OTO-selector "otsu" FK pattern), its
    resolved definitions entry becomes an `allOf: [$ref: '#/definitions/
    __attachment']` indirection rather than inlining `properties`
    directly -- the bare lookup silently found nothing and fell back to
    the wrong `'number'` default.
    """
    prop = (_raw_def('attachment', schema).get('properties') or {}).get('type')
    if not prop:
        return 'number'
    return get_ts_type(prop)


def attachment_type_values(schema: dict) -> list[str] | None:
    """The string members of `attachment.type` when it is an enum, else None (a plain number).

    The direct-attachment REST route checks the request's `type` against these before it reaches Prisma.
    """
    prop = (_raw_def('attachment', schema).get('properties') or {}).get('type') or {}
    values = prop.get('enum')
    if isinstance(values, list) and values and all(isinstance(v, str) for v in values):
        return list(values)
    return None


def reaction_type_ts(schema: dict) -> str:
    """TS type for the `type` param threaded through the comment-reactions
    feature (toggle server action, toggle API route, CommentReactionSummary /
    reactionCounts / myReactionTypes). Mirrors reaction.type's actual field
    type (plain `number` by default, or the nativeEnum literal union once
    reaction.type has been migrated to a Prisma enum) so hand-offs to
    prisma.reaction.create/findUnique/groupBy type-check without a cast.
    """
    prop = ((schema.get('definitions') or {}).get('reaction') or {}).get('properties', {}).get('type')
    if not prop:
        return 'number'
    return get_ts_type(prop)


def chart_context(ctx: dict, schema: dict) -> dict:
    chart_cfg = ctx.get('chart_cfg')
    if not chart_cfg:
        return {}

    model      = ctx['model']
    model_def  = ctx['model_def']
    row_by     = chart_cfg['row_by']
    start_field = chart_cfg.get('start_field', 'start_time')
    end_field   = chart_cfg.get('end_field', 'end_time')
    span        = chart_cfg.get('span', 'week')

    props = model_def.get('properties', {})
    fk_field    = f'{row_by}_id'
    label_field = 'name'
    for prop_name, prop in props.items():
        rel = prop.get('x-relationship', {})
        if rel.get('target') == row_by:
            fk_field    = prop_name
            label_field = rel.get('labelField', 'name')
            break

    exclude = {fk_field, start_field, end_field, 'id', 'created_at', 'updated_at', 'creator_id'}
    required = set(model_def.get('required') or [])
    extra_fields   = []
    extra_selects  = []
    tooltip_prop   = ''

    for field_name, prop in props.items():
        if field_name in exclude or field_name not in required:
            continue
        actual = _get_actual_type(prop)
        enum_vals = prop.get('enum')
        if actual == 'string' and prop.get('format') in ('date', 'date-time', 'time'):
            # Deliberately excluded from the chart projection, whichever of
            # date/date-time/time the column resolves to -- not just
            # 'date-time' (a required 'date' column left half-excluded would
            # otherwise fall to the plain-string branch below and receive a
            # raw Prisma `Date` into a field typed `string`, the same TS2322
            # class PR#389/#390 already fixed for Decimal, just unfixed for
            # this format). page_chart.tsx is an async server component, so
            # formatting a DateTime here would render it in the server's
            # timezone, not the client's local time our display convention
            # requires; correct display needs the formatting done
            # client-side in GanttChart via lib/_format.ts's
            # formatLabelValue, which is out of this task's scope. start_field
            # /end_field already carry the chart's time information, so
            # little is lost by dropping this column from the tooltip.
            continue
        elif actual == 'string':
            extra_fields.append({'name': field_name, 'ts_type': 'string'})
            if prop.get('_prisma_decimal_type'):
                # Decimal columns arrive from Prisma as decimal.js instances,
                # not a plain string -- stringify here the same way
                # getters.ts's decimal_display_columns does for an entity's
                # own Decimal columns (build_context.py), rather than
                # assigning the raw instance into a field this interface
                # types as `string`. (PR#389 -- untouched here.)
                extra_selects.append(
                    f'{field_name}: item.{field_name} !== null && item.{field_name} !== undefined '
                    f'? item.{field_name}.toString() : item.{field_name},'
                )
            else:
                extra_selects.append(f'{field_name}: item.{field_name},')
            if not tooltip_prop:
                tooltip_prop = f'item.{field_name}'
        elif actual in ('integer', 'number') and isinstance(enum_vals, list) and _has_string_labels(enum_vals):
            extra_fields.append({'name': field_name, 'ts_type': 'number'})
            extra_selects.append(f'{field_name}: item.{field_name},')
            if not tooltip_prop:
                labels = ', '.join(f"'{v}'" for v in enum_vals)
                tooltip_prop = f"([{labels}] as const)[item.{field_name} as number] ?? String(item.{field_name})"
        elif actual in ('integer', 'number'):
            # A plain Int/Float scalar (also covers a numeric enum with no
            # string labels, e.g. an ordinal-only legacy int-enum -- falls
            # through the branch above since `_has_string_labels` is False,
            # and is shown here as its raw ordinal). Prisma returns a native
            # JS `number` for Int (and for Float, if this generator ever
            # supports it -- it currently does not: schema_deriver.py's
            # `_SCALAR_JSON_TYPE` has no `Float` entry, so this branch is
            # reached only via `Int` today), so no stringification is needed
            # here, unlike Decimal (which round-trips through decimal.js
            # specifically to avoid float rounding error, not because
            # numbers in general are unsafe). BigInt is likewise absent from
            # `_SCALAR_JSON_TYPE` -- a BigInt column is rejected with a
            # SchemaDivergenceError during Stage-4 derivation, long before it
            # could ever reach this function, so no BigInt branch is needed
            # here either: it is already fail-closed, upstream.
            extra_fields.append({'name': field_name, 'ts_type': 'number'})
            extra_selects.append(f'{field_name}: item.{field_name},')
            if not tooltip_prop:
                tooltip_prop = f'String(item.{field_name})'
        elif actual == 'boolean':
            # Deliberately excluded from the chart projection, not a silent
            # unknown-type drop -- a bare true/false carries little context
            # in a Gantt-row tooltip, and mapping it to a human-readable
            # Yes/No would mean inventing a new x-* schema key absent a
            # concrete need. Revisit if a consumer schema actually asks for
            # this.
            continue
        else:
            # Fail-closed: a required column whose resolved JSON-schema type
            # isn't one of the above must fail generation loudly, not vanish
            # silently from the chart projection.
            raise ValueError(
                f"chart_context: entity '{model}' field '{field_name}' has "
                f"unhandled scalar type '{actual!r}' for the chart projection"
            )

    # parseFnBody per span
    if span == 'week':
        parse_fn_body = (
            "  if (dateStr && /^\\d{4}-\\d{2}-\\d{2}$/.test(dateStr)) {\n"
            "    const d = new Date(dateStr);\n"
            "    if (!isNaN(d.getTime())) return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));\n"
            "  }\n"
            "  const now = new Date();\n"
            "  const dow = now.getUTCDay();\n"
            "  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() - dow));"
        )
        query_range_code = (
            "  const DAY_MS = 86400000;\n"
            "  const queryStart = new Date(periodStart.getTime() - DAY_MS);\n"
            "  const queryEnd   = new Date(periodStart.getTime() + 8 * DAY_MS);"
        )
    elif span == 'month':
        parse_fn_body = (
            "  if (dateStr && /^\\d{4}-\\d{2}-\\d{2}$/.test(dateStr)) {\n"
            "    const d = new Date(dateStr);\n"
            "    if (!isNaN(d.getTime())) return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1));\n"
            "  }\n"
            "  const now = new Date();\n"
            "  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));"
        )
        query_range_code = (
            "  const queryStart = new Date(Date.UTC(periodStart.getUTCFullYear(), periodStart.getUTCMonth(), 0));\n"
            "  const queryEnd   = new Date(Date.UTC(periodStart.getUTCFullYear(), periodStart.getUTCMonth() + 1, 2));"
        )
    else:  # year
        parse_fn_body = (
            "  if (dateStr && /^\\d{4}-\\d{2}-\\d{2}$/.test(dateStr)) {\n"
            "    const d = new Date(dateStr);\n"
            "    if (!isNaN(d.getTime())) return new Date(Date.UTC(d.getUTCFullYear(), 0, 1));\n"
            "  }\n"
            "  const now = new Date();\n"
            "  return new Date(Date.UTC(now.getUTCFullYear(), 0, 1));"
        )
        query_range_code = (
            "  const queryStart = new Date(Date.UTC(periodStart.getUTCFullYear() - 1, 11, 30));\n"
            "  const queryEnd   = new Date(Date.UTC(periodStart.getUTCFullYear() + 1, 0, 2));"
        )

    return {
        'row_by': row_by,
        'start_field': start_field,
        'end_field': end_field,
        'fk_field': fk_field,
        'label_field': label_field,
        'span': span,
        'extra_fields': extra_fields,
        'extra_selects': extra_selects,
        'tooltip_prop': tooltip_prop,
        'parse_fn_body': parse_fn_body,
        'query_range_code': query_range_code,
    }


# ---------------------------------------------------------------------------
# page_list
# ---------------------------------------------------------------------------

# Kinds of the REST list's per-column clause shapes (build_context._column_filter_kind) the panel
# offers a filter control for, and the panel's name for each. A `date` column is sort-only.
_LIST_QUERY_KINDS = {
    'string': 'text', 'enum': 'enum', 'boolean': 'boolean',
    'number': 'number', 'decimal': 'decimal', 'date': 'date',
}
_LIST_QUERY_FILTER_KINDS = ('text', 'number', 'decimal', 'boolean', 'enum')
# Columns that hold a record id: never a useful thing to search or sort by in the panel.
_LIST_QUERY_ID_COLUMNS = frozenset({'id', 'creator_id', 'assignee_id'})


def _list_query_code(ctx: dict, enum_ns_list: list[dict]) -> str:
    """The object literal of the list's `listQuery` prop (lib/_list_query.ts `ListQuerySpec`).

    Built from the same allow-list the REST list reads (`sort_filter_fields`, the per-column kinds
    and the relation display columns of `getters.ts`), so the panel offers exactly what the list
    accepts. Foreign-key id columns are left out in favor of their relation display column, and so are the
    internal bridge FK columns (`approvable_id`, `attachable_id`, ...), which no user sorts or filters by.
    Labels come from the `Fields` namespace at render time, falling back to the title-cased name.
    """
    kinds: dict = ctx.get('sort_filter_field_kinds') or {}
    enum_members: dict = ctx.get('sort_filter_enum_members') or {}
    fk_columns = {
        r['prop_name']
        for r in list(ctx.get('parent_rels_raw', [])) + list(ctx.get('selector_oto_rels', []))
    }
    skipped = fk_columns | _LIST_QUERY_ID_COLUMNS | set(ctx.get('sort_filter_panel_excluded') or [])

    panel_fields: list[tuple[str, str]] = []  # (key, kind)
    for column in ctx.get('sort_filter_fields') or []:
        if column in skipped:
            continue
        panel_fields.append((column, _LIST_QUERY_KINDS.get(kinds.get(column, 'string'), 'text')))
    for relation, _label_column in ctx.get('sort_filter_relation_fields') or []:
        panel_fields.append((relation, 'text'))
    if not panel_fields:
        return ''

    enum_label_vars = {
        e['var_name']: e for e in enum_ns_list if e.get('is_native_enum')
    }
    # The search box matches the columns declared `x-trigram-filter: true`; an entity that declares
    # none has no search box.
    search_keys = list(ctx.get('trigram_search_fields') or [])

    def fields_code() -> str:
        lines = []
        for key, kind in panel_fields:
            camel = to_camel_case(key)
            label = f"tf.has('{camel}') ? tf('{camel}') : {to_title_case(key)!r}"
            extra = ''
            if kind == 'enum' and key in enum_members:
                options = ', '.join(repr(str(v)) for v in enum_members[key])
                extra = f", options: [{options}]"
                var_name = f'{camel}Labels'
                if var_name in enum_label_vars:
                    extra += f", optionLabels: {var_name}"
            lines.append(f"            {{ key: '{key}', label: {label}, kind: '{kind}'{extra} }}")
        return ',\n'.join(lines)

    def keys_code(keys: list[str]) -> str:
        return '[' + ', '.join(f"'{k}'" for k in keys) + ']'

    sort_keys = [key for key, _kind in panel_fields]
    filter_keys = [key for key, kind in panel_fields if kind in _LIST_QUERY_FILTER_KINDS]
    return (
        "{\n"
        f"          fields: [\n{fields_code()},\n          ],\n"
        f"          sortKeys: {keys_code(sort_keys)},\n"
        f"          filterKeys: {keys_code(filter_keys)},\n"
        f"          searchKeys: {keys_code(search_keys)},\n"
        "        }"
    )


def page_list_context(ctx: dict, schema: dict | None = None) -> dict:
    parent     = ctx['parent']
    model_def  = ctx['model_def']
    gen_cfg    = ctx['gen_cfg']
    xdisplay_table = ctx.get('xdisplay_table')
    has_chart  = ctx['has_chart']
    parent_pascal = ctx['parent_pascal']
    parent_camel  = ctx['parent_camel']

    model_props = model_def.get('properties', {})
    formatting_entries = []
    formatting_keys: set[str] = set()
    enum_ns_list = []       # [{var_name, ns, keys}]
    display_fields_code = ''
    primary_field = ''

    # Build map from relation display name (e.g. 'epic') to {label_field, target}.
    # parent_rels_raw entries: { prop_name: 'epic_id', label_field: 'title' | [...], ... }
    rel_label_map: dict[str, dict[str, object]] = {}
    for r in list(ctx.get('parent_rels_raw', [])) + list(ctx.get('selector_oto_rels', [])):
        prop = r['prop_name']
        if prop.endswith('_id'):
            rel_label_map[prop[:-3]] = {
                'label_field':         r['label_field'],
                'target':              r.get('target', ''),
            }

    # Set when any list-page formatting expression invokes formatLabelValue —
    # the generated page_list.tsx must then import it from '@/lib/_format'.
    list_uses_format_label_value = False
    # Set when any list-page formatting expression invokes formatDecimalDisplay —
    # the generated page_list.tsx must then import it from '@/lib/_decimal_format'
    # (Prisma-free — page_list.tsx is a client-bundle-adjacent module, never
    # '@/lib/_decimal' itself, which imports the Node.js Prisma client as a value).
    list_uses_decimal_format = False

    def add_formatting(field_name: str, expr: str) -> None:
        if field_name in formatting_keys:
            return
        formatting_keys.add(field_name)
        formatting_entries.append(f'    {field_name}: {expr},')

    def _label_expr_for_rel(field_name: str, rel_info: dict) -> str:
        """Build the formatting expression for a relation column (list page)."""
        nonlocal list_uses_format_label_value
        target = rel_info.get('target') or ''
        built = build_label_expression(
            f'item.{field_name}',
            rel_info['label_field'],
            target,
            schema or {},
        )
        if built['has_format']:
            list_uses_format_label_value = True
        # Guard: when item.{field_name} is null/undefined, deep accesses inside
        # the expression already short-circuit via ?., so we just need to
        # evaluate the expression. formatLabelValue handles nullish itself.
        return built['expression']

    def _decimal_expr_for(field_name: str, scale: int) -> str:
        nonlocal list_uses_decimal_format
        list_uses_decimal_format = True
        return f"formatDecimalDisplay(item.{field_name}, {int(scale)})"

    def add_entity_select_labels(field_name: str) -> None:
        """An `x-entity-select` column holds an entity name; the list shows its EntityLabel dictionary word."""
        var_name = f'{to_camel_case(field_name)}Labels'
        entries = [(o['value'], o['key']) for o in ctx.get('entity_select_options') or []]
        if not any(e['var_name'] == var_name for e in enum_ns_list):
            enum_ns_list.append({'var_name': var_name, 'ns': 'EntityLabel', 'entries': entries, 'is_native_enum': True})
        add_formatting(field_name, f"{var_name}[item.{field_name} as string] ?? item.{field_name}")

    if xdisplay_table:
        fields_code_parts = []
        for item in xdisplay_table:
            field_name = list(item.keys())[0]
            config     = item[field_name] or {}
            field_key  = to_camel_case(field_name)
            width      = config.get('width', 200)

            prop = model_props.get(field_name)
            # GridColDef.type/valueOptions for the column's real MUI filter
            # control (app-generator#756 scope B): a value dropdown for
            # enum, a date/datetime picker, a checkbox for boolean, a number
            # box for number/decimal. Left unset for FK relation display
            # columns (field_name in rel_label_map) -- unlike enum's small
            # fixed member set, a relation's value space is the target
            # table's rows, a materially different (async-autocomplete)
            # feature, not a natural extension of this fix.
            is_relation_col = field_name in rel_label_map
            grid_type_attr = ''
            value_options_attr = ''

            if prop:
                actual   = _get_actual_type(prop)
                enum_vals = prop.get('enum')
                enum_ns  = prop.get('x-enum-namespace')
                native_ns = _native_enum_ns(prop)

                if native_ns and isinstance(enum_vals, list) and _has_string_labels(enum_vals):
                    var_name = f'{to_camel_case(field_name)}Labels'
                    entries = [(v, _native_enum_key(v)) for v in enum_vals]
                    if not any(e['var_name'] == var_name for e in enum_ns_list):
                        enum_ns_list.append({'var_name': var_name, 'ns': native_ns, 'entries': entries, 'is_native_enum': True})
                    add_formatting(field_name, f"{var_name}[item.{field_name} as string] ?? item.{field_name}")
                    if not is_relation_col:
                        grid_type_attr = ", type: 'singleSelect'"
                        options = ', '.join(f"{{ value: '{v}', label: {var_name}['{v}'] }}" for v, _k in entries)
                        value_options_attr = f", valueOptions: [{options}]"
                elif actual in ('integer', 'number') and isinstance(enum_vals, list) and _has_string_labels(enum_vals):
                    var_name = f'{to_camel_case(field_name)}Labels'
                    ns_to_use = enum_ns or 'Fields'
                    entries = [
                        (i, f"{field_name}_{v}" if isinstance(v, str) and not str(v).lstrip('-').isdigit() else str(v))
                        if not enum_ns
                        else (i, v.lower()[0] + v[1:] if isinstance(v, str) and not str(v).lstrip('-').isdigit() else str(v))
                        for i, v in enumerate(enum_vals)
                    ]
                    # avoid duplicates
                    if not any(e['var_name'] == var_name for e in enum_ns_list):
                        enum_ns_list.append({'var_name': var_name, 'ns': ns_to_use, 'entries': entries, 'is_native_enum': False})
                    add_formatting(field_name, f"{var_name}[item.{field_name} as number] ?? ''")
                    if not is_relation_col:
                        grid_type_attr = ", type: 'singleSelect'"
                        options = ', '.join(f"{{ value: {i}, label: {var_name}[{i}] }}" for i, _k in entries)
                        value_options_attr = f", valueOptions: [{options}]"
                elif actual == 'string' and prop.get('x-entity-select'):
                    add_entity_select_labels(field_name)
                elif actual == 'string' and prop.get('x-decimal-scale') is not None:
                    add_formatting(field_name, _decimal_expr_for(field_name, prop['x-decimal-scale']))

                if not grid_type_attr and not is_relation_col:
                    if actual == 'boolean':
                        grid_type_attr = ", type: 'boolean'"
                    elif actual in ('integer', 'number') or prop.get('_prisma_decimal_type'):
                        grid_type_attr = ", type: 'number'"
                    elif prop.get('format') == 'date':
                        grid_type_attr = ", type: 'date'"
                    elif prop.get('format') in ('date-time', 'time'):
                        # 'time' has no dedicated MUI GridColDef type (same
                        # constraint already documented at this file's other
                        # date/time column-type site, ~L4023) -- reuse
                        # 'dateTime' rather than leaving it untyped (untyped
                        # would default to a text 'contains' filter against
                        # a native Prisma DateTime/@db.Timetz column, the
                        # exact class of crash app-generator#756 fixed for
                        # date/date-time). The date component the picker
                        # attaches is a non-issue: buildFilter's 'date' kind
                        # (build_context.py's _column_filter_kind, which
                        # 'time' now shares) hands the value straight to
                        # Prisma, and Postgres casts any timestamp-shaped
                        # comparison value to `timetz` before comparing --
                        # empirically confirmed (cmd_1195/subtask_1195b) to
                        # discard the date part regardless of what the
                        # picker's date happens to be.
                        grid_type_attr = ", type: 'dateTime'"

            if config.get('primary'):
                primary_field = field_name

            # If this field is a relationship object, format it server-side (no functions to client)
            if field_name in rel_label_map:
                rel_info = rel_label_map[field_name]
                add_formatting(field_name, _label_expr_for_rel(field_name, rel_info))

            fmt = model_props[field_name].get('format') if field_name in model_props else None
            format_attr = f", format: '{fmt}'" if fmt in ('date-time', 'date', 'time') else ''
            # x-uri-kind: link fields render as a clickable external link
            # (cmd_792). image-kind
            # uri fields are deliberately left as plain text here — this repo
            # draws uri images nowhere inside a grid cell (cmd_792 ruling).
            uri_kind_attr = ", uriKind: 'link'" if get_uri_kind(model_props.get(field_name, {})) == 'link' else ''
            fields_code_parts.append(f"          {{ field: '{field_name}', headerName: tf('{field_key}'), width: {width}{format_attr}{uri_kind_attr}{grid_type_attr}{value_options_attr} }}")

        display_fields_code = ',\n'.join(fields_code_parts)

    if not xdisplay_table:
        for field_name, rel_info in rel_label_map.items():
            add_formatting(field_name, _label_expr_for_rel(field_name, rel_info))

        for field_name, prop in model_props.items():
            actual = _get_actual_type(prop)
            enum_vals = prop.get('enum')
            enum_ns = prop.get('x-enum-namespace')
            native_ns = _native_enum_ns(prop)
            if native_ns and isinstance(enum_vals, list) and _has_string_labels(enum_vals):
                var_name = f'{to_camel_case(field_name)}Labels'
                entries = [(v, _native_enum_key(v)) for v in enum_vals]
                if not any(e['var_name'] == var_name for e in enum_ns_list):
                    enum_ns_list.append({'var_name': var_name, 'ns': native_ns, 'entries': entries, 'is_native_enum': True})
                add_formatting(field_name, f"{var_name}[item.{field_name} as string] ?? item.{field_name}")
            elif actual in ('integer', 'number') and isinstance(enum_vals, list) and _has_string_labels(enum_vals):
                var_name = f'{to_camel_case(field_name)}Labels'
                ns_to_use = enum_ns or 'Fields'
                entries = [
                    (i, f"{field_name}_{v}" if isinstance(v, str) and not str(v).lstrip('-').isdigit() else str(v))
                    if not enum_ns
                    else (i, v.lower()[0] + v[1:] if isinstance(v, str) and not str(v).lstrip('-').isdigit() else str(v))
                    for i, v in enumerate(enum_vals)
                ]
                if not any(e['var_name'] == var_name for e in enum_ns_list):
                    enum_ns_list.append({'var_name': var_name, 'ns': ns_to_use, 'entries': entries, 'is_native_enum': False})
                add_formatting(field_name, f"{var_name}[item.{field_name} as number] ?? ''")
            elif actual == 'string' and prop.get('x-entity-select'):
                add_entity_select_labels(field_name)
            elif actual == 'string' and prop.get('x-decimal-scale') is not None:
                add_formatting(field_name, _decimal_expr_for(field_name, prop['x-decimal-scale']))

    list_query_code = _list_query_code(ctx, enum_ns_list)

    needs_formatting = bool(formatting_entries)
    formatted_var    = f'formatted{parent_pascal}s'
    src_var          = formatted_var if needs_formatting else f'{parent_camel}s'

    force_cards   = gen_cfg.get('listDisplay') == 'cards'
    list_component = 'CardListClient' if force_cards else 'ResponsiveListClient'

    return {
        'list_component':     list_component,
        'display_fields_code': display_fields_code,
        'primary_field':      primary_field,
        'needs_formatting':   needs_formatting,
        'formatting_entries': '\n'.join(formatting_entries),
        'enum_ns_list':       enum_ns_list,
        'src_var':            src_var,
        'needs_tf':           bool(xdisplay_table),
        'list_query_code':    list_query_code,
        'needs_tc':           has_chart,
        'list_uses_format_label_value': list_uses_format_label_value,
        'list_uses_decimal_format': list_uses_decimal_format,
    }


# ---------------------------------------------------------------------------
# actions.ts
# ---------------------------------------------------------------------------

def can_save_and_continue(ctx: dict) -> bool:
    """Whether the entity's form offers a "Save and continue editing" button.

    Needs an update path (an `/edit/[id]` route to stay on or land on), so
    `x-generate.edit: false` never gets one. Two kinds of entity are excluded
    because staying on the form after a save would be wrong for them:
    - x-payment: a create ends at the Stripe Checkout page, and the record is
      provisional until it is paid.
    - approval-locked records (`has_edit_guard`): a save can fire the approval
      `submit_on` edge and lock the record, after which the next save on the
      same screen would always be refused.
    The per-user part (update permission on `/new`) is decided at render time
    from the permissions the page already passes to the form.
    """
    return (
        bool(ctx.get('can_update'))
        and not ctx.get('is_payment')
        and not ctx.get('has_edit_guard')
    )


def actions_context(ctx: dict) -> dict:
    parent        = ctx['parent']
    model         = ctx['model']
    parent_pascal = ctx['parent_pascal']
    can_create    = ctx['can_create']
    can_update    = ctx['can_update']
    can_delete    = ctx['can_delete']
    parent_params = ctx['parent_params']
    non_comment_ch = ctx['non_comment_ch']
    child_args    = ctx['child_args_for_call']
    form_data_gets = ctx['form_data_gets']
    child_form_data_extractions = ctx['child_form_data_extractions']
    item_context_select = ctx['item_context_select']
    has_children  = bool(non_comment_ch)
    reservation_config = ctx.get('reservation_config')
    has_reservation = bool(reservation_config and reservation_config.get('mode') == 'count')
    should_filter_by_org = bool(ctx.get('should_filter_by_org'))
    org_relationship_optional = bool(ctx.get('org_relationship_optional'))

    # cmd_565: mirror the REST POST guard — a plain read-only field can never
    # be supplied by the client, even on create. x-server-value fields are
    # excluded (own dedicated resolution, see service.ts.jinja2).
    readonly_fields_create_reject = ctx.get('readonly_fields_create_reject') or []
    _ro_reject_lines = '\n'.join(
        f"    if (data.get('{f}') !== null) {{ throw new Error('Field {f} is read-only and cannot be set'); }}"
        for f in readonly_fields_create_reject
    )
    # Guarded form: only checked on the create branch (`id` absent) of a
    # combined create+update action. Unguarded form: the action is create-only.
    _ro_reject_guarded   = f"  if (!id) {{\n{_ro_reject_lines}\n  }}\n" if _ro_reject_lines else ''
    _ro_reject_unguarded = f"{_ro_reject_lines}\n" if _ro_reject_lines else ''

    sep = ', ' if (parent_params and child_args) else ''
    full_child_args = f'{sep}{child_args}' if child_args else ''

    # Flatten rel extraction code and update args
    flatten_rels_raw = ctx.get('flatten_rels', [])
    non_m2o_flatten = [r for r in flatten_rels_raw if not r['is_m2o']]

    def _flatten_field_extraction_expr(form_key: str, f: dict) -> str:
        # Array-of-$ref fields ship as repeated form entries under a
        # `field[]` key (the FormUpsert appends one per item via
        # `formData.append('{prop}__{name}[]', value)`). `data.getAll`
        # returns them as `FormDataEntryValue[]`; cast to `string[]`.
        if f.get('is_array'):
            return f"data.getAll('{form_key}[]') as string[]"
        ftype = f['prop_type']
        fmt   = f.get('format')
        null  = f.get('nullable', True)
        raw   = f"data.get('{form_key}')"
        if ftype == 'string' and fmt in ('date', 'date-time', 'time'):
            return f"{raw} ? new Date({raw} as string) : null" if null else f"new Date({raw} as string)"
        if ftype in ('integer', 'number'):
            return f"{raw} ? Number({raw}) : null" if null else f"Number({raw})"
        if ftype == 'boolean':
            return f"{raw} === 'true'"
        return f"({raw} as string | null) || null" if null else f"{raw} as string"

    def _flatten_field_ts_type(f: dict) -> str:
        if f.get('is_array'):
            return 'string[]'
        ftype = f['prop_type']
        fmt   = f.get('format')
        null  = f.get('nullable', True)
        sfx   = ' | null' if null else ''
        if ftype == 'string' and fmt in ('date', 'date-time', 'time'):
            return f'Date{sfx}'
        if ftype in ('integer', 'number'):
            return f'number{sfx}'
        if ftype == 'boolean':
            return 'boolean'
        return f'string{sfx}'

    flatten_extractions_lines: list[str] = []
    flatten_update_var_names: list[str] = []

    for _flat in non_m2o_flatten:
        _prop    = _flat['prop_name']
        _fields  = [f for f in _flat['fields'] if not f.get('is_fk')]
        if not _fields:
            continue
        _var     = to_camel_case(_prop) + 'UpdateData'
        _ts_type = '{ ' + '; '.join(
            f"{f['name']}: {_flatten_field_ts_type(f)}" for f in _fields
        ) + ' }'
        # Truthy gate: scalar fields use `data.get(key)`; array fields use
        # `data.getAll(key[]).length > 0`. The form may have only changed
        # the array (e.g., added a symptom) — keep that path live.
        _gate_scalars = [f"'{_prop}__{f['name']}'" for f in _fields if not f.get('is_array')]
        _gate_arrays  = [f"data.getAll('{_prop}__{f['name']}[]').length > 0" for f in _fields if f.get('is_array')]
        _gate_parts: list[str] = []
        if _gate_scalars:
            _gate_parts.append(
                f"[{', '.join(_gate_scalars)}].some(k => {{ const v = data.get(k); return v !== null && v !== ''; }})"
            )
        _gate_parts.extend(_gate_arrays)
        _gate_expr = ' || '.join(_gate_parts) if _gate_parts else 'false'
        _field_exprs  = '\n'.join(
            "    " + f['name'] + ": " + _flatten_field_extraction_expr(f'{_prop}__{f["name"]}', f) + ","
            for f in _fields
        )
        flatten_extractions_lines.append(
            f"  const {_var}: {_ts_type} | null = {_gate_expr}\n"
            f"    ? {{\n{_field_exprs}\n    }}\n"
            f"    : null;"
        )
        flatten_update_var_names.append(_var)

    flatten_extractions_code = '\n'.join(flatten_extractions_lines)
    flatten_args_str = (', ' + ', '.join(flatten_update_var_names)) if flatten_update_var_names else ''

    def _actor_and_existing_block(indent: str) -> str:
        # GAP-2 fix (cmd_452): org-scoped entities must retrieve actorId before the
        # existence check (needed by getAssociatedOrganizations) and re-fetch the
        # target row through an org-filtered findFirst, not a global findUnique —
        # otherwise requireRecordPermission() can only see creator_id/assignee_id and a
        # user with general.update can edit any org's record by id. Applied to
        # every findUnique-before-update site in this function (not only the
        # audited line) since they share the identical gap. should_filter_by_org
        # is False for the overwhelming majority of entities, so this branch is
        # opt-in and leaves every non-org-scoped entity's generated actions.ts
        # byte-identical to the pre-fix output (see the `else` arm below and its
        # callers) — confirmed via cmd_452's golden-diff forward check.
        #
        # The explicit `if (!existing) throw` below is NOT optional: requireRecordPermission()
        # needs a record, and a null `existing` cannot be passed to it (the type has no
        # null). Without the throw, the code would have to fall back to an entity-only check,
        # which passes for any caller holding a general.update grant, and the subsequent
        # update<Parent>() call would then write to `id` unconditionally — the org-scoped
        # findFirst above would filter the *read* but have zero effect on the *write*.
        # Denying immediately on a null `existing` is what actually stops the cross-org mutation.
        # actorId must already be declared in the enclosing function scope (before
        # the if/else this is nested in) — every should_filter_by_org call site
        # below declares it up front, precisely so it's still in scope for the
        # update/create calls later in the function body.
        # cmd_632: honor org_relationship_optional (cmd_611/612) here the same
        # way remove<Parent>() (actions.ts.jinja2), get<Parent>Detail()
        # (getters.ts.jinja2), and the CSV import route (api_import_route.ts.
        # jinja2) already do — unconditional OR-null, no actor-org-count
        # guard. `organization_id: { in: [...] }` never matches NULL in SQL,
        # so without the OR-null branch an org-less record — legitimately
        # createable once organization stops being required — throws
        # 'Not found' on every future update by its own creator, permanently.
        # Harmless no-op when org is required: organization_id is never null
        # there, so the extra OR branch never fires (matches the
        # org_relationship_optional definition itself).
        #
        # cmd_632 first tried gating the OR-null branch on `_orgIds.length > 0`
        # (mirroring search_helpers.ts.jinja2's `associatedOrgIds.length > 0`
        # guard), reasoning that a completely org-less actor shouldn't be
        # granted access to an org-less row either. That guard was WRONG for
        # this call site: it broke the very case this fix targets (parent1's
        # UI 3.3 test) — the default seeded test session-user has zero org
        # memberships too (org membership is only established by tasks that
        # explicitly create one, e.g. populate<Parent>Dependencies, which 3.3
        # doesn't call for entities with no primary FK), so gating on
        # `_orgIds.length > 0` denied the record's own creator, not just
        # strangers. Empirically re-verified (cmd_632, actual re-run) against
        # the codebase's own established convention: EVERY other
        # org_relationship_optional call site except search_helpers.ts.jinja2
        # already uses the unconditional OR-null with no such guard — search
        # is the outlier (a bulk cross-entity listing surface with no
        # per-record creator check to fall back on), not the model to copy
        # here. Reverted to match the dominant, already-shipped shape.
        #
        # This means a general.update actor with literally zero org
        # memberships (not the record's creator) CAN also reach an org-less
        # record via this existence check — same pre-existing gap already
        # present in api_detail_route.ts.jinja2 (parent1 api G3.4, reported
        # separately, not fixed here — out of this cmd's scope). Fixing it
        # here alone, while every sibling call site keeps the unconditional
        # shape, would just create a new, undocumented inconsistency between
        # otherwise-identical existence checks on the same model.
        _org_where = (
            "OR: [{ organization_id: { in: _orgIds } }, { organization_id: null }]"
            if org_relationship_optional
            else "organization_id: { in: _orgIds }"
        )
        return (
            f"{indent}const _orgs = await getAssociatedOrganizations(actorId);\n"
            f"{indent}const _orgIds = _orgs.map((o) => o.id);\n"
            f"{indent}const existing = await prisma.{model}.findFirst({{ where: {{ id, {_org_where} }}, select: {item_context_select} }});\n"
            f"{indent}if (!existing) throw new AppError('NOT_FOUND', 'Not found');\n"
        )

    def _wrap_call_with_catch(call_stmt: str, indent: str) -> str:
        """Wrap a single create/update service call in a try/catch that
        converts a thrown AppError (and, for reservation entities, the
        reservation-specific error classes) into an ActionFailure return
        value instead of letting it propagate to the React Server
        Components render boundary, where production builds erase the
        message ("Minified React error #441" — see
        docs/knowledge/error-message-framework.md). Anything else is a
        truly unexpected error and is re-thrown to error.tsx unchanged.

        ReservationMutationError maps to its own 'RESERVATION_LOCKED'
        errorCode, distinct from 'CONFLICT'. Both are field-less, and
        field-less 'CONFLICT' is exactly what a real assertNotStale
        snapshot mismatch also produces, so collapsing them together made
        a reservation-allocation rejection display as a stale-update
        warning. See docs/knowledge/error-message-framework.md.

        logSecurityEventForError(e) runs first: a denial, expired session or
        rate-limit hit returned as an ActionFailure writes the same
        [security-event] line handleApiError writes for it on REST, including
        one thrown by hand in consumer code (Issue #1307,
        docs/knowledge/logging-inventory.md)."""
        lines = [
            f"{indent}try {{",
            f"{indent}  await enforceActionRateLimit(actorId);",
            f"{indent}  {call_stmt}",
            f"{indent}}} catch (e) {{",
            f"{indent}  logSecurityEventForError(e);",
            f"{indent}  if (e instanceof AppError) {{",
            f"{indent}    return {{ ok: false, errorCode: e.code, field: e.field, reason: e.reason, ...((m: {{ messageKey?: string; messageArgs?: Record<string, string | number> }}) => (m.messageKey ? {{ messageKey: m.messageKey, messageArgs: m.messageArgs }} : {{}}))(e) }} satisfies ActionFailure;",
            f"{indent}  }}",
        ]
        if has_reservation:
            lines += [
                f"{indent}  if (e instanceof ReservationMutationError) {{",
                f"{indent}    return {{ ok: false, errorCode: 'RESERVATION_LOCKED' }} satisfies ActionFailure;",
                f"{indent}  }}",
                f"{indent}  if (e instanceof InsufficientPoolCapacityError) {{",
                f"{indent}    return {{ ok: false, errorCode: 'CAPACITY' }} satisfies ActionFailure;",
                f"{indent}  }}",
            ]
        lines += [
            f"{indent}  throw e;",
            f"{indent}}}",
        ]
        return "\n".join(lines)

    def _wrap_block_with_catch(block: str, indent: str) -> str:
        """Same as _wrap_call_with_catch, but for a multi-line statement
        block (already newline-terminated) instead of a single call —
        used to wrap the requireRecordPermission()/existence-check section of
        upsertXxx, which throws AppError('PERMISSION_DENIED' | 'NOT_FOUND',
        ...) via lib/authz.ts's requireRecordPermission and _actor_and_existing_block
        above. Never needs the reservation-specific branches: those errors
        only originate from the create/update service call, not a
        permission check."""
        return (
            f"{indent}try {{\n"
            f"{block}"
            f"{indent}}} catch (e) {{\n"
            f"{indent}  logSecurityEventForError(e);\n"
            f"{indent}  if (e instanceof AppError) {{\n"
            f"{indent}    return {{ ok: false, errorCode: e.code, field: e.field, reason: e.reason, ...((m: {{ messageKey?: string; messageArgs?: Record<string, string | number> }}) => (m.messageKey ? {{ messageKey: m.messageKey, messageArgs: m.messageArgs }} : {{}}))(e) }} satisfies ActionFailure;\n"
            f"{indent}  }}\n"
            f"{indent}  throw e;\n"
            f"{indent}}}\n"
        )

    # x-payment (Issue #775): a created record is provisional until paid, so
    # the create branch keeps the Checkout URL add{Parent}() returns and the
    # action redirects the buyer there (actions.ts.jinja2) instead of to the list.
    is_payment = bool(ctx.get('is_payment')) and can_create
    _create_call_expr = f'add{parent_pascal}(actorId, {parent_params}{full_child_args}{flatten_args_str})'
    # "Save and continue editing": a create keeps the new id so the action can
    # land on /edit/[id]. Mutually exclusive with x-payment (see
    # can_save_and_continue).
    can_continue = can_save_and_continue(ctx)
    # x-create-inline: another entity's form saves a new record of this one
    # through this same action, in a dialog, and needs the new id back (see
    # actions.ts.jinja2). validate.py rejects an x-payment target, so the
    # is_payment term is only a guard for callers that skip validation.
    inline_create_target = bool(ctx.get('is_inline_create_target')) and can_create and not is_payment
    _keeps_created_id = can_create and (can_continue or inline_create_target)
    _create_stmt = (
        f'_checkoutUrl = (await {_create_call_expr}).checkoutUrl;' if is_payment
        else f'_createdId = (await {_create_call_expr}).id;' if _keeps_created_id
        else f'await {_create_call_expr};'
    )

    # The self-only account view: changing the password needs the current
    # password on the settings screen, exactly as on the REST
    # routes. The form posts the new password in plain text and the current one
    # as `current_password` (plus `mfa_code` when the account has MFA on);
    # the same confirmCredentialChange() the routes use
    # decides, and only the hash it returns is stored. It runs after the
    # permission check and before any write.
    credential_password_var = ctx.get('credential_password_var')
    credential_email_var = ctx.get('credential_email_var')
    credential_confirmation = bool(ctx.get('credential_confirmation'))

    # The service receives the confirmed hash, never the submitted value.
    _update_params = (
        re.sub(rf"\b{re.escape(credential_password_var)}\b", '_credential.password', parent_params)
        if credential_confirmation and credential_password_var else parent_params
    )
    # Issue #1400: and the confirmed email address -- the current one while a
    # change waits for the link sent to the new address (email verification on).
    if credential_confirmation and credential_email_var:
        _update_params = re.sub(
            rf"(?<![\w.]){re.escape(credential_email_var)}(?![\w:])", '_credential.email', _update_params,
        )

    def _credential_block(indent: str) -> str:
        if not credential_confirmation:
            return ''
        return (
            f"{indent}let _credential: Awaited<ReturnType<typeof confirmCredentialChange>>;\n"
            f"{indent}try {{\n"
            f"{indent}  _credential = await confirmCredentialChange(id, {{\n"
            f"{indent}    password: {credential_password_var},\n"
            f"{(indent + '    email: ' + credential_email_var + ',' + chr(10)) if credential_email_var else ''}"
            f"{indent}    currentPassword: data.get('current_password'),\n"
            f"{indent}    mfaCode: data.get('mfa_code'),\n"
            f"{indent}  }});\n"
            f"{indent}}} catch (e) {{\n"
            f"{indent}  logSecurityEventForError(e);\n"
            f"{indent}  // A VALIDATION failure on the field the refusal is about: current_password,\n"
            f"{indent}  // mfa_code (MFA on) or password (too weak).\n"
            f"{indent}  if (e instanceof ApiError) return credentialActionFailure(e) satisfies ActionFailure;\n"
            f"{indent}  throw e;\n"
            f"{indent}}}\n"
        )

    def _upsert_body(has_ch: bool) -> str:
        _flatten_block = (f"{flatten_extractions_code}\n" if flatten_extractions_code else "")
        if can_create and can_update:
            create_call = _create_stmt
            update_call = f'await update{parent_pascal}(actorId, id, {_update_params}{full_child_args}{flatten_args_str}, srcSnapshotRaw);'
            if has_reservation:
                if should_filter_by_org:
                    _perm_block = (
                        f"  if (id) {{\n"
                        + _actor_and_existing_block("    ") +
                        f"    await requireRecordPermission('{parent}', 'update', existing);\n"
                        f"  }} else {{\n"
                        f"    await requireEntityPermission('{parent}', 'create');\n"
                        f"  }}\n"
                    )
                    return (
                        f"  const id = data.get('id') as string | null;\n"
                        f"  const srcSnapshotRaw = data.get('__src_snapshot') as string | null;\n"
                        f"  const actorId = await getSessionUserIdOrThrow();\n"
                        + _wrap_block_with_catch(_perm_block, "  ")
                        + f"{form_data_gets}\n"
                        + (f"{child_form_data_extractions}\n" if has_ch else "")
                        + _flatten_block
                        + _ro_reject_guarded +
                        f"\n  if (id) {{\n"
                        + _credential_block("    ") + _wrap_call_with_catch(update_call, "    ") + "\n"
                        f"  }} else {{\n"
                        + _wrap_call_with_catch(create_call, "    ") + "\n"
                        f"  }}"
                    )
                _perm_block = (
                    f"  if (id) {{\n"
                    f"    const existing = await prisma.{model}.findUnique({{ where: {{ id }}, select: {item_context_select} }});\n"
                    f"    if (!existing) throw new AppError('NOT_FOUND', 'Not found');\n"
                    f"    await requireRecordPermission('{parent}', 'update', existing);\n"
                    f"  }} else {{\n"
                    f"    await requireEntityPermission('{parent}', 'create');\n"
                    f"  }}\n"
                )
                return (
                    f"  const id = data.get('id') as string | null;\n"
                    f"  const srcSnapshotRaw = data.get('__src_snapshot') as string | null;\n"
                    + _wrap_block_with_catch(_perm_block, "  ")
                    + f"{form_data_gets}\n"
                    + (f"{child_form_data_extractions}\n" if has_ch else "")
                    + _flatten_block
                    + _ro_reject_guarded +
                    f"  const actorId = await getSessionUserIdOrThrow();\n\n"
                    f"  if (id) {{\n"
                    + _credential_block("    ") + _wrap_call_with_catch(update_call, "    ") + "\n"
                    f"  }} else {{\n"
                    + _wrap_call_with_catch(create_call, "    ") + "\n"
                    f"  }}"
                )
            if should_filter_by_org:
                _perm_block = (
                    f"  if (id) {{\n"
                    + _actor_and_existing_block("    ") +
                    f"    await requireRecordPermission('{parent}', 'update', existing);\n"
                    f"  }} else {{\n"
                    f"    await requireEntityPermission('{parent}', 'create');\n"
                    f"  }}\n"
                )
                return (
                    f"  const id = data.get('id') as string | null;\n"
                    f"  const srcSnapshotRaw = data.get('__src_snapshot') as string | null;\n"
                    f"  const actorId = await getSessionUserIdOrThrow();\n"
                    + _wrap_block_with_catch(_perm_block, "  ")
                    + f"{form_data_gets}\n"
                    + (f"{child_form_data_extractions}\n" if has_ch else "")
                    + _flatten_block
                    + _ro_reject_guarded +
                    f"\n  if (id) {{\n"
                    + _credential_block("    ") + _wrap_call_with_catch(update_call, "    ") + "\n"
                    f"  }} else {{\n"
                    + _wrap_call_with_catch(create_call, "    ") + "\n"
                    f"  }}"
                )
            _perm_block = (
                f"  if (id) {{\n"
                f"    const existing = await prisma.{model}.findUnique({{ where: {{ id }}, select: {item_context_select} }});\n"
                f"    if (!existing) throw new AppError('NOT_FOUND', 'Not found');\n"
                f"    await requireRecordPermission('{parent}', 'update', existing);\n"
                f"  }} else {{\n"
                f"    await requireEntityPermission('{parent}', 'create');\n"
                f"  }}\n"
            )
            return (
                f"  const id = data.get('id') as string | null;\n"
                f"  const srcSnapshotRaw = data.get('__src_snapshot') as string | null;\n"
                + _wrap_block_with_catch(_perm_block, "  ")
                + f"{form_data_gets}\n"
                + (f"{child_form_data_extractions}\n" if has_ch else "")
                + _flatten_block
                + _ro_reject_guarded +
                f"  const actorId = await getSessionUserIdOrThrow();\n\n"
                f"  if (id) {{\n"
                + _credential_block("    ") + _wrap_call_with_catch(update_call, "    ") + "\n"
                f"  }} else {{\n"
                + _wrap_call_with_catch(create_call, "    ") + "\n"
                f"  }}"
            )
        elif can_update:
            if should_filter_by_org:
                _perm_block = (
                    _actor_and_existing_block("  ") +
                    f"  await requireRecordPermission('{parent}', 'update', existing);\n"
                )
                return (
                    f"  const id = data.get('id') as string | null;\n"
                    f"  const srcSnapshotRaw = data.get('__src_snapshot') as string | null;\n"
                    f"  if (!id) throw new Error('Create not supported');\n"
                    f"  const actorId = await getSessionUserIdOrThrow();\n"
                    + _wrap_block_with_catch(_perm_block, "  ")
                    + f"{form_data_gets}\n"
                    + (f"{child_form_data_extractions}\n" if has_ch else "")
                    + _flatten_block +
                    "\n" + _credential_block("  ") + _wrap_call_with_catch(
                        f'await update{parent_pascal}(actorId, id, {_update_params}{full_child_args}{flatten_args_str}, srcSnapshotRaw);',
                        "  ",
                    )
                )
            _perm_block = (
                f"  const existing = await prisma.{model}.findUnique({{ where: {{ id }}, select: {item_context_select} }});\n"
                f"  if (!existing) throw new AppError('NOT_FOUND', 'Not found');\n"
                f"  await requireRecordPermission('{parent}', 'update', existing);\n"
            )
            return (
                f"  const id = data.get('id') as string | null;\n"
                f"  const srcSnapshotRaw = data.get('__src_snapshot') as string | null;\n"
                f"  if (!id) throw new Error('Create not supported');\n"
                + _wrap_block_with_catch(_perm_block, "  ")
                + f"{form_data_gets}\n"
                + (f"{child_form_data_extractions}\n" if has_ch else "")
                + _flatten_block +
                f"\n  const actorId = await getSessionUserIdOrThrow();\n"
                + _credential_block("  ")
                + _wrap_call_with_catch(
                    f'await update{parent_pascal}(actorId, id, {_update_params}{full_child_args}{flatten_args_str}, srcSnapshotRaw);',
                    "  ",
                )
            )
        else:  # create only
            # Mirror the can_update-only branch's symmetric
            # `if (!id) throw new Error('Create not supported');` guard. An
            # orphaned edit page (left over from before this entity's
            # x-generate.edit flipped to false, and no longer regenerated)
            # can still render FormUpsert.tsx with an existing record's id,
            # which form_upsert.tsx.jinja2 unconditionally stuffs into
            # FormData (`formData.set('id', src.id)`) regardless of
            # can_update. Without this guard, a create-only body never reads
            # `id` at all and silently calls add{Parent}(), producing a
            # duplicate row instead of surfacing the mismatch. `src.id` is
            # `''` for a genuine new-entity form (page_new.tsx), so this
            # never fires on the normal create path.
            _perm_block = f"  await requireEntityPermission('{parent}', 'create');\n"
            return (
                f"  const id = data.get('id') as string | null;\n"
                f"  if (id) throw new Error('Update not supported');\n"
                + _wrap_block_with_catch(_perm_block, "  ")
                + f"{form_data_gets}\n"
                + (f"{child_form_data_extractions}\n" if has_ch else "")
                + _ro_reject_unguarded +
                f"\n  const actorId = await getSessionUserIdOrThrow();\n"
                + _wrap_call_with_catch(_create_stmt, "  ")
            )

    service_fns = [
        f'add{parent_pascal}'    if can_create else '',
        f'update{parent_pascal}' if can_update else '',
        f'delete{parent_pascal}' if can_delete else '',
        f'assertDeleteReferencesReachable{parent_pascal}' if can_delete and ctx.get('delete_reference_check') else '',
    ]
    error_imports = ', InsufficientPoolCapacityError, ReservationMutationError' if has_reservation else ''
    service_imports = ', '.join(f for f in service_fns if f) + error_imports

    return {
        'service_imports': service_imports,
        'credential_confirmation': credential_confirmation and can_update,
        'can_continue': can_continue,
        'inline_create_target': inline_create_target,
        'upsert_body': (
            '  let _checkoutUrl: string | undefined;\n' if is_payment else ''
        ) + (
            # The mode is read before anything else so a failed save (which
            # returns early) never reaches the redirect below.
            "  const _continueEditing = data.get('__continue') === '1';\n"
            if can_continue else ''
        ) + (
            # Return-id mode saves a NEW record only. An update would already
            # have been written by the time the id is returned, so the mix is
            # refused before anything runs.
            "  const _returnId = data.get('__return_id') === '1';\n"
            "  if (_returnId && data.get('id')) {\n"
            "    return { ok: false, errorCode: 'VALIDATION' } satisfies ActionFailure;\n"
            "  }\n"
            if inline_create_target else ''
        ) + (
            '  let _createdId: string | undefined;\n' if _keeps_created_id else ''
        ) + _upsert_body(has_children),
    }


# ---------------------------------------------------------------------------
# service.ts
# ---------------------------------------------------------------------------

def _build_reservation_mutation_guard_update(rc: dict, model: str, schema: dict | None = None) -> str:
    """Generate TypeScript update guard that rejects criteria changes after allocation."""
    if rc.get('transaction_strategy') == 'ledger_transaction':
        return _build_reservation_mutation_guard_update_ledger(rc, model, schema)
    res          = rc.get('result') or {}
    alloc_entity = res.get('allocationEntity') or ''
    parent_field = res.get('parentField') or f'{model}_id'
    lines_entity = rc.get('lines_entity') or ''
    lines_prop   = rc.get('lines') or 'items'
    lines_var    = to_camel_case(lines_prop)

    req          = rc.get('request') or {}
    criteria     = req.get('criteria') or {}
    qty_field    = req.get('quantityField', 'quantity')

    header = (
        f"    // Reservation mutation guard: reject criteria changes after allocation\n"
        f"    const _allocationCount = await tx.{alloc_entity}.count({{\n"
        f"      where: {{ {parent_field}: id }},\n"
        f"    }});\n"
        f"    if (_allocationCount > 0) {{\n"
    )

    if not lines_entity:
        # count mode without lines: compare parent entity quantity directly
        return (
            header +
            f"      const _existing = await tx.{model}.findUnique({{\n"
            f"        where: {{ id }},\n"
            f"        select: {{ {qty_field}: true }},\n"
            f"      }});\n"
            f"      if (_existing && _existing.{qty_field} !== {qty_field}) {{\n"
            f"        throw new ReservationMutationError('Cannot modify reservation criteria after allocation.');\n"
            f"      }}\n"
            f"    }}"
        )

    # count mode with lines: compare line items
    # select fields: all criteria keys + quantity field (deduplicated)
    select_fields_set = list(dict.fromkeys(list(criteria.keys()) + [qty_field]))
    select_fields_str = ', '.join(f'{f}: true' for f in select_fields_set)

    # per-row comparison: criteria keys + quantity field
    check_parts = [f'ex.{f} !== incoming.{f}' for f in select_fields_set]
    criteria_check = ' || '.join(check_parts)

    return (
        header +
        f"      const _existingLines = await tx.{lines_entity}.findMany({{\n"
        f"        where: {{ {model}_id: id }},\n"
        f"        select: {{ id: true, {select_fields_str} }},\n"
        f"      }});\n"
        f"      const _existingMap = new Map(_existingLines.map(i => [i.id, i]));\n"
        f"      const _existingIds = new Set(_existingLines.map(i => i.id));\n"
        f"      const _incomingWithId = {lines_var}Items.filter(i => i.id);\n"
        f"      const _incomingIds = new Set(_incomingWithId.map(i => i.id as string));\n"
        f"      const _mutated =\n"
        f"        {lines_var}Items.some(i => !i.id) ||\n"
        f"        [..._existingIds].some(eid => !_incomingIds.has(eid)) ||\n"
        f"        _incomingWithId.some(incoming => {{\n"
        f"          const ex = _existingMap.get(incoming.id as string);\n"
        f"          return ex !== undefined && ({criteria_check});\n"
        f"        }});\n"
        f"      if (_mutated) {{\n"
        f"        throw new ReservationMutationError('Cannot modify reservation criteria after allocation.');\n"
        f"      }}\n"
        f"    }}"
    )


def _build_reservation_mutation_guard_delete(rc: dict, model: str) -> str:
    """Generate TypeScript delete guard that rejects delete when allocation exists."""
    if rc.get('transaction_strategy') == 'ledger_transaction':
        return _build_reservation_mutation_guard_delete_ledger(rc, model)
    res          = rc.get('result') or {}
    alloc_entity = res.get('allocationEntity') or ''
    parent_field = res.get('parentField') or f'{model}_id'

    return (
        f"  // Reservation mutation guard: reject delete when allocation exists\n"
        f"  const _allocationCount = await prisma.{alloc_entity}.count({{\n"
        f"    where: {{ {parent_field}: {{ in: ids }} }},\n"
        f"  }});\n"
        f"  if (_allocationCount > 0) {{\n"
        f"    throw new ReservationMutationError('Cannot delete {model} with existing reservation allocation.');\n"
        f"  }}"
    )


def _reservation_self_case_has_approvable_bridge(rc: dict, model: str, schema: dict | None) -> bool:
    """True for x-reservation's self case (ledger_transaction, no lines_entity)
    when the model's own approvable_id is a cmd_296 one-to-one_bridge — i.e.
    approvable is already pre-created (and approval_request(s) + notify
    already handled by the standard afterCreate mechanism), so
    _build_ledger_reservation_allocation_code must not create/notify a
    second one. See that function's docstring for the full rationale."""
    if rc.get('transaction_strategy') != 'ledger_transaction' or rc.get('lines_entity'):
        return False
    prop = _status_prop_defn(schema, model, 'approvable_id')
    rel = prop.get('x-relationship') or {}
    return rel.get('type') == 'one-to-one_bridge' and rel.get('target') == 'approvable'


def _build_ledger_reservation_allocation_code(
    rc: dict, model: str, schema: dict | None = None, row_var: str = 'created',
) -> str:
    """Generate the TypeScript reserve phase for strategy: ledger_transaction.

    No allocationEntity: each pool claim is written as an inventory_transaction
    ledger row (event_type='reserve', quantity_delta=0 — O-4) instead of an
    allocation table row, and the line entity's own bridge FK
    (result.lineTransactionableField) records which transactions belong to it.

    Lines case (has_lines=True, e.g. purchase_per_item): the line's own
    approvable + approval_request(s) are pre-created and nested-created with
    the parent (see get_approval_lines_props / _build_approval_lines_*_code —
    the ledger_transaction lines prop is folded into that same mechanism),
    so this function only claims inventory and links the bridge FK here —
    it does not touch approvable at all, and never back-fills approvable_id.

    Self case (has_lines=False, no lines_entity): if the model's own
    approvable_id is declared `x-relationship.type: one-to-one_bridge`
    (cmd_296 leave_request-style one_to_one_pre_creates — the normal way an
    x-approval entity gets a NOT NULL approvable_id), that bridge has
    already created the approvable and set approvable_id in `created`'s own
    initial insert, BEFORE this function's code ever runs (see
    service.ts.jinja2: one_to_one_pre_creates → the `created = tx.model
    .create()` call → reservation_allocation_code) — AND the template's
    standard afterCreate hook (service_after_create_stub.ts.jinja2, gated
    purely on a one-to-one_bridge/selector relation to `approvable`
    existing, independent of x-reservation) already creates the matching
    approval_request(s) and calls notifyApprovalRequestCreated right after
    this function returns. In that case this function must touch approvable
    *nothing at all* — claim inventory and link the ledger bridge FK only.
    Creating approval_request(s) here too would double them (and double the
    notification) against the one afterCreate already makes (cmd_734,
    otsui_2 — two earlier attempts at this fix each introduced
    a different bug: removing the bridge entirely broke `next build`
    because a plain FK renders a real Autocomplete pointing at `approvable`,
    which has no generated getters.ts to import; keeping the bridge but
    still having this function create its own approval_request(s) doubled
    them against afterCreate's — verified by reading the actual generated
    service.ts + service_after_create.ts, not by inspection of either file
    alone). Falls back to create-then-back-fill (approvable AND
    approval_request(s), notifying itself) only for a hypothetical future
    entity that has x-reservation's self case without an x-approval
    one-to-one_bridge of its own — in which case no afterCreate logic will
    ever run for it, so this function is the only place notify can happen.

    cmd_847: row_var names the in-scope entity-row variable holding the id
    (and, self-case only, the request fields) this allocation reads/writes
    against. Defaults to 'created' (the create-path call site); the
    submit-time call site (has_reservation AND has_submit_on) passes
    'updated' or another row variable already in scope at its edge trigger.
    """
    pool           = rc.get('pool') or {}
    req            = rc.get('request') or {}
    pol            = rc.get('policy') or {}
    res            = rc.get('result') or {}

    # OD-1: domain resolution (required — no defaults)
    domain_key = rc.get('ledger_domain')
    if not domain_key:
        raise ValueError(
            f"x-reservation for {model!r}: transaction.ledgerDomain is required (OD-1)"
        )
    _domain               = resolve_ledger_domain(schema or {}, domain_key)
    pool_entity           = _domain['pool']
    ledger_entity         = _domain['ledger']
    transactionable_entity = _domain['transactionable']
    # cmd_546: pool entity's own item/location/lot/expiration column names
    # (OD-1 domain config) — replaces literal 'product_id'/'location'/
    # 'lot_number'/'expiration_date' hardcodes in the ledger row below, which
    # silently broke (TypeScript error, not a generator-time failure) for any
    # consumer naming these columns differently.
    item_field       = _domain['item_field']
    location_field   = _domain['location_field']
    lot_field        = _domain['lot_field']
    expiration_field = _domain['expiration_field']
    bin_field        = _domain.get('bin_field')  # cmd_991: OPT-IN
    # cmd_562: location_field is an id-FK on both the pool and ledger
    # entities (same shape as item_field) — the ledger row write is a plain
    # id copy, not a denormalized display-string snapshot. This removes the
    # build_label_expression/prisma-include machinery cmd_550 (PR #269)
    # built to render a `.name`-equivalent snapshot string; that whole
    # design (and its fix) is obsolete once the column is an id itself.

    pool_qty_field = pool.get('quantityField', 'quantity')
    pool_res_field = pool.get('reservedField', 'reserved_quantity')
    lines_prop     = rc.get('lines')
    lines_entity   = rc.get('lines_entity') or ''
    req_qty_field  = req.get('quantityField', 'quantity')
    criteria       = req.get('criteria') or {}
    policy_order   = pol.get('orderBy') or []
    line_txable_f  = res.get('lineTransactionableField')
    if not line_txable_f:
        raise ValueError(
            f"x-reservation for {model!r}: result.lineTransactionableField is required (OD-1)"
        )
    entity_name    = lines_entity or model
    has_lines      = rc.get('hasLines', bool(lines_entity))
    self_qty_field = rc.get('selfQuantityField', req_qty_field)
    # See docstring: self case defers entirely to the standard afterCreate
    # mechanism when the model itself declares the cmd_296 one-to-one_bridge
    # pattern for approvable_id.
    _has_approvable_bridge = _reservation_self_case_has_approvable_bridge(rc, model, schema)

    def _order_entry(field: str, direction: str) -> str:
        if direction == 'asc_nulls_last':
            return f"{{ {field}: {{ sort: 'asc', nulls: 'last' }} }}"
        if direction == 'desc_nulls_first':
            return f"{{ {field}: {{ sort: 'desc', nulls: 'first' }} }}"
        return f"{{ {field}: '{direction}' }}"

    order_parts: list[str] = []
    for item in policy_order:
        for field, direction in item.items():
            order_parts.append(_order_entry(field, str(direction)))
    order_str = ', '.join(order_parts)

    # Self case (no lines_entity) has no per-line loop variable — `_line` is
    # only ever bound inside the lines-case `for (const _line of
    # _reservationLines)` loop below. criteria must instead read off `created`
    # (this cmd_734: the self case's request.criteria was previously
    # unexercised by any schema entity — see this function's docstring —
    # so this `_line` reference had never been generated for real and the
    # bug was latent).
    _criteria_source = '_line' if lines_entity else f'({row_var} as Record<string, unknown>)'
    _criteria_cast   = '' if lines_entity else ' as string'
    criteria_lines = [f'          {k}: {_criteria_source}.{v}{_criteria_cast},' for k, v in criteria.items()]
    criteria_str   = '\n'.join(criteria_lines) if criteria_lines else ''
    where_clause = f"          {pool_qty_field}: {{ gt: 0 }},"
    if criteria_str:
        where_clause = criteria_str + '\n' + f"          {pool_qty_field}: {{ gt: 0 }},"

    # Per-line body: claim inventory via ledger rows against one shared bridge.
    claim_body = (
        f"      const _candidates = await tx.{pool_entity}.findMany({{\n"
        f"        where: {{\n"
        f"{where_clause}\n"
        f"        }},\n"
        + (f"        orderBy: [{order_str}],\n" if order_str else '') +
        f"      }});\n"
        f"      const bridge = await tx.{transactionable_entity}.create({{ data: {{}} }});\n"
        f"      for (const _candidate of _candidates) {{\n"
        f"        if (_remaining <= 0) break;\n"
        f"        const _available = _candidate.{pool_qty_field} - _candidate.{pool_res_field};\n"
        f"        if (_available <= 0) continue;\n"
        f"        const _claim = Math.min(_remaining, _available);\n"
        f"        const _claimResult = await tx.{pool_entity}.updateMany({{\n"
        f"          where: {{ id: _candidate.id, {pool_res_field}: {{ lte: _candidate.{pool_qty_field} - _claim }} }},\n"
        f"          data: {{ {pool_res_field}: {{ increment: _claim }} }}, // O-4: quantity unchanged on reserve\n"
        f"        }});\n"
        f"        if (_claimResult.count > 0) {{\n"
        f"          _remaining -= _claim;\n"
        f"          await tx.{ledger_entity}.create({{\n"
        f"            data: {{\n"
        f"              {line_txable_f}: bridge.id,\n"
        f"              event_type: 'reserve',\n"
        f"              quantity_delta: 0,\n"
        f"              reserved_delta: _claim,\n"
        f"              {item_field}: _candidate.{item_field},\n"
        f"              {location_field}: _candidate.{location_field},\n"
        f"              {lot_field}: _candidate.{lot_field},\n"
        f"              {expiration_field}: _candidate.{expiration_field},\n"
        + (f"              {bin_field}: _candidate.{bin_field}, // cmd_991, opt-in\n" if bin_field else '') +
        f"              created_by_id: actorId,\n"
        f"              creator_id: actorId,\n"
        f"              updater_id: actorId,\n"
        f"            }},\n"
        f"          }});\n"
        f"        }}\n"
        f"      }}\n"
        f"      if (_remaining > 0) {{\n"
        f"        throw new InsufficientPoolCapacityError(\n"
        f"          `Insufficient inventory for {entity_name} line`\n"
        f"        );\n"
        f"      }}\n"
    )

    # Self case only (no lines_entity), fallback path (no pre-existing
    # approvable_id bridge — see docstring): create approvable +
    # approval_request(s) inline via the standard shared block
    # (_build_approval_create_block_for_entity), since no afterCreate logic
    # will otherwise ever run for this entity to do it.
    approval_body = (
        f"\n"
        f"      const approvable = await tx.approvable.create({{ data: {{}} }});\n"
        + _build_approval_create_block_for_entity(
            approvable_id_expr='approvable.id',
            actor_id_expr='actorId',
            flows_var='_approvalFlows',
            role_ids_var='_creatorRoleIds',
            tx_var='tx',
            indent='      ',
            target_entity_name=entity_name,
            target_id_expr=f'{row_var}.id',
        )
        + "\n"
    )

    header_comment = (
        f"    // Reservation (strategy: ledger_transaction): allocate {pool_entity} via\n"
        f"    // inventory_transaction ledger rows (O-4/O-6/O-8) — no allocation entity.\n"
    )
    approval_lookup_header = (
        f"    const _creator = await tx.user.findUnique({{\n"
        f"      where: {{ id: actorId }},\n"
        f"      select: {{ roles: {{ select: {{ id: true }} }} }},\n"
        f"    }});\n"
        f"    const _creatorRoleIds = _creator?.roles.map((r) => r.id) ?? [];\n"
        f"    const _approvalFlows = await tx.approval_flow.findMany({{\n"
        f"      where: {{ entity_name: '{entity_name}' }},\n"
        f"    }});\n"
    )

    if not lines_entity:
        # count mode without lines: the request entity itself is the single line
        if _has_approvable_bridge:
            # approvable + approval_request(s) + notify are already fully
            # handled by the standard one-to-one_bridge + afterCreate
            # mechanism (see docstring) — claim inventory and link the
            # ledger bridge FK only, nothing approval-related.
            return (
                header_comment +
                f"    {{\n"
                f"      let _remaining = ({row_var} as Record<string, unknown>).{self_qty_field} as number;\n"
                + claim_body +
                f"      await tx.{model}.update({{\n"
                f"        where: {{ id: {row_var}.id }},\n"
                f"        data: {{\n"
                f"          {line_txable_f}: bridge.id,\n"
                f"        }},\n"
                f"      }});\n"
                f"    }}"
            )
        return (
            header_comment + approval_lookup_header +
            f"    {{\n"
            f"      let _remaining = ({row_var} as Record<string, unknown>).{self_qty_field} as number;\n"
            + claim_body + approval_body +
            f"      await tx.{model}.update({{\n"
            f"        where: {{ id: {row_var}.id }},\n"
            f"        data: {{\n"
            f"          {line_txable_f}: bridge.id,\n"
            f"          approvable_id: approvable.id,\n"
            f"        }},\n"
            f"      }});\n"
            f"    }}"
        )

    # Lines case (e.g. purchase_per_item): approvable_id was already set on
    # each line by the parent's nested-create (get_approval_lines_props pre-
    # create/post-create mechanism — see docstring). Only the inventory
    # claim + bridge link happen here; approvable is never touched.
    return (
        header_comment +
        f"    const _reservationLines = await tx.{lines_entity}.findMany({{\n"
        f"      where: {{ {model}_id: {row_var}.id }},\n"
        f"    }});\n"
        f"    for (const _line of _reservationLines) {{\n"
        f"      let _remaining = (_line as Record<string, unknown>).{req_qty_field} as number;\n"
        + claim_body +
        f"      await tx.{lines_entity}.update({{\n"
        f"        where: {{ id: _line.id }},\n"
        f"        data: {{\n"
        f"          {line_txable_f}: bridge.id,\n"
        f"        }},\n"
        f"      }});\n"
        f"    }}"
    )


def _build_reservation_mutation_guard_update_ledger(rc: dict, model: str, schema: dict | None = None) -> str:
    """Mutation guard for strategy: ledger_transaction (no allocationEntity).

    A line counts as "allocated" once it has a non-null lineTransactionableField.

    cmd_847: when the lines_entity itself declares x-approval (e.g.
    purchase_order.items -> purchase_per_item -- see get_approval_lines_props),
    delegates to _build_reservation_guard_and_resubmit_approval_lines instead
    of the bulk "any line allocated -> block every structural change" check
    below -- see that function's docstring for the per-line/resubmission
    design. schema is required for that path (resolves x-ledger-entities and
    checks the lines_entity's own x-approval declaration); the plain
    (non-approval-lines) lines case below is unaffected either way.
    """
    res            = rc.get('result') or {}
    line_txable_f  = res.get('lineTransactionableField')
    if not line_txable_f:
        raise ValueError(f"x-reservation for {model!r}: result.lineTransactionableField is required")
    lines_entity   = rc.get('lines_entity') or ''
    lines_prop     = rc.get('lines') or 'items'
    lines_var      = to_camel_case(lines_prop)

    req         = rc.get('request') or {}
    criteria    = req.get('criteria') or {}
    qty_field   = req.get('quantityField', 'quantity')

    if not lines_entity:
        return (
            f"    // Reservation mutation guard (ledger_transaction): reject criteria changes after allocation\n"
            f"    const _existingSelf = await tx.{model}.findUnique({{\n"
            f"      where: {{ id }},\n"
            f"      select: {{ {qty_field}: true, {line_txable_f}: true }},\n"
            f"    }});\n"
            f"    if (_existingSelf?.{line_txable_f} && _existingSelf.{qty_field} !== {qty_field}) {{\n"
            f"      throw new ReservationMutationError('Cannot modify reservation criteria after allocation.');\n"
            f"    }}"
        )

    select_fields_set = list(dict.fromkeys(list(criteria.keys()) + [qty_field]))
    select_fields_str = ', '.join(f'{f}: true' for f in select_fields_set)
    check_parts = [f'ex.{f} !== incoming.{f}' for f in select_fields_set]
    criteria_check = ' || '.join(check_parts)

    _lines_entity_has_approval = approval_key.has(_raw_def(lines_entity, schema or {}))
    if lines_entity and _lines_entity_has_approval:
        return _build_reservation_guard_and_resubmit_approval_lines(
            rc, model, schema or {}, lines_entity, lines_var, line_txable_f,
            select_fields_str, select_fields_set,
        )

    return (
        f"    // Reservation mutation guard (ledger_transaction): reject criteria changes after allocation\n"
        f"    const _allocatedCount = await tx.{lines_entity}.count({{\n"
        f"      where: {{ {model}_id: id, {line_txable_f}: {{ not: null }} }},\n"
        f"    }});\n"
        f"    if (_allocatedCount > 0) {{\n"
        f"      const _existingLines = await tx.{lines_entity}.findMany({{\n"
        f"        where: {{ {model}_id: id }},\n"
        f"        select: {{ id: true, {select_fields_str} }},\n"
        f"      }});\n"
        f"      const _existingMap = new Map(_existingLines.map(i => [i.id, i]));\n"
        f"      const _existingIds = new Set(_existingLines.map(i => i.id));\n"
        f"      const _incomingWithId = {lines_var}Items.filter(i => i.id);\n"
        f"      const _incomingIds = new Set(_incomingWithId.map(i => i.id as string));\n"
        f"      const _mutated =\n"
        f"        {lines_var}Items.some(i => !i.id) ||\n"
        f"        [..._existingIds].some(eid => !_incomingIds.has(eid)) ||\n"
        f"        _incomingWithId.some(incoming => {{\n"
        f"          const ex = _existingMap.get(incoming.id as string);\n"
        f"          return ex !== undefined && ({criteria_check});\n"
        f"        }});\n"
        f"      if (_mutated) {{\n"
        f"        throw new ReservationMutationError('Cannot modify reservation criteria after allocation.');\n"
        f"      }}\n"
        f"    }}"
    )


def _build_reservation_guard_and_resubmit_approval_lines(
    rc: dict,
    model: str,
    schema: dict,
    lines_entity: str,
    lines_var: str,
    line_txable_f: str,
    select_fields_str: str,
    select_fields_set: list[str],
) -> str:
    """cmd_847 (per subtask_847e/847h design): per-line mutation guard +
    resubmission for x-approval-lines lines under a ledger_transaction
    reservation (e.g. purchase_order.items -> purchase_per_item).

    Per-line, not per-parent: a line's own NET ledger allocation
    (sum(reserved_delta) over every ledger row sharing its bridge FK) gates
    whether ITS OWN value change is blocked -- not whether any OTHER line
    under the same parent was ever allocated. This is what makes a withdrawn
    line's release (x-approval.on_withdrawn -> service_after_withdraw.ts,
    subtask_847e task_II) actually unlock that one line: the withdrawal's
    'cancel' ledger rows net its bridge back to zero, so _lineNet becomes 0
    even though {line_txable_f} itself stays non-null forever (it is never
    cleared -- the bridge is reused, not replaced, on resubmission below).

    A net-zero line only resubmits if it is genuinely a withdrawn line
    (latestRoundRequests non-empty and every row 'withdrawn' -- same
    round-based lookup as 844c/847c/submit_predicate.ts, no separate
    condition invented here). A net-zero line with no approval history at
    all (never submitted) is a plain, unrestricted edit -- nothing to
    resubmit.

    Resubmission reuses the line's EXISTING bridge (never creates a second
    one or re-links {line_txable_f}) and claims fresh pool capacity against
    it, then opens a new approval_request round via
    _build_approval_create_block_for_entity -- mirrors
    _build_approval_lines_post_create_code's per-line block, but keyed off
    an existing line's own approvable_id instead of a freshly pre-created one.

    cmd_856 [変更2] (subtask_856a design, ruling recorded there): new-line
    addition is no longer guarded at all here, regardless of whether any
    existing line is locked -- a brand-new line (no id) carries no
    allocation and no approval history of its own, so there is no invariant
    left to protect by blocking it. The per-line value-change/deletion
    guard above (locked lines only) is unchanged -- this removes only the
    old bulk "_anyLineLocked && {lines_var}Items.some((i) => !i.id)"
    addition guard.

    cmd_856 [変更5]: the withdrawn-check/resubmit-claim/new-approval_request
    machinery described above (paragraphs 3-4) applies only when the lines
    entity has NO x-approval.submit_on of its own. When it does (e.g.
    purchase_per_item post-subtask_856a), resubmission is reached
    exclusively through that line's own submit_for_approval action (change
    4) -- this function then never resubmits at all, so a net-zero line's
    value edit (withdrawn or never-submitted alike) is just a plain,
    unrestricted edit.
    """
    res = rc.get('result') or {}
    req = rc.get('request') or {}
    pool = rc.get('pool') or {}
    pol = rc.get('policy') or {}
    criteria = req.get('criteria') or {}
    req_qty_field = req.get('quantityField', 'quantity')
    pool_qty_field = pool.get('quantityField', 'quantity')
    pool_res_field = pool.get('reservedField', 'reserved_quantity')
    line_mutated_check = ' || '.join(f'_existing.{f} !== _incoming.{f}' for f in select_fields_set)

    domain_key = rc.get('ledger_domain')
    if not domain_key:
        raise ValueError(f"x-reservation for {model!r}: transaction.ledgerDomain is required (OD-1)")
    _domain = resolve_ledger_domain(schema, domain_key)
    pool_entity = _domain['pool']
    ledger_entity = _domain['ledger']
    item_field = _domain['item_field']
    location_field = _domain['location_field']
    lot_field = _domain['lot_field']
    expiration_field = _domain['expiration_field']
    bin_field = _domain.get('bin_field')  # cmd_991: OPT-IN

    def _order_entry(field: str, direction: str) -> str:
        if direction == 'asc_nulls_last':
            return f"{{ {field}: {{ sort: 'asc', nulls: 'last' }} }}"
        if direction == 'desc_nulls_first':
            return f"{{ {field}: {{ sort: 'desc', nulls: 'first' }} }}"
        return f"{{ {field}: '{direction}' }}"

    order_parts = [
        _order_entry(field, str(direction))
        for item in (pol.get('orderBy') or [])
        for field, direction in item.items()
    ]
    order_str = ', '.join(order_parts)

    criteria_lines = [f'            {k}: _incoming.{v},' for k, v in criteria.items()]
    criteria_str = '\n'.join(criteria_lines) if criteria_lines else ''
    where_clause = f"            {pool_qty_field}: {{ gt: 0 }},"
    if criteria_str:
        where_clause = criteria_str + '\n' + where_clause

    resubmit_claim = (
        f"      {{\n"
        f"        let _remaining = _incoming.{req_qty_field} as number;\n"
        f"        const _candidates = await tx.{pool_entity}.findMany({{\n"
        f"          where: {{\n"
        f"{where_clause}\n"
        f"          }},\n"
        + (f"          orderBy: [{order_str}],\n" if order_str else '') +
        f"        }});\n"
        f"        for (const _candidate of _candidates) {{\n"
        f"          if (_remaining <= 0) break;\n"
        f"          const _available = _candidate.{pool_qty_field} - _candidate.{pool_res_field};\n"
        f"          if (_available <= 0) continue;\n"
        f"          const _claim = Math.min(_remaining, _available);\n"
        f"          const _claimResult = await tx.{pool_entity}.updateMany({{\n"
        f"            where: {{ id: _candidate.id, {pool_res_field}: {{ lte: _candidate.{pool_qty_field} - _claim }} }},\n"
        f"            data: {{ {pool_res_field}: {{ increment: _claim }} }},\n"
        f"          }});\n"
        f"          if (_claimResult.count > 0) {{\n"
        f"            _remaining -= _claim;\n"
        f"            await tx.{ledger_entity}.create({{\n"
        f"              data: {{\n"
        f"                {line_txable_f}: _existing.{line_txable_f} as string,\n"
        f"                event_type: 'reserve',\n"
        f"                quantity_delta: 0,\n"
        f"                reserved_delta: _claim,\n"
        f"                {item_field}: _candidate.{item_field},\n"
        f"                {location_field}: _candidate.{location_field},\n"
        f"                {lot_field}: _candidate.{lot_field},\n"
        f"                {expiration_field}: _candidate.{expiration_field},\n"
        + (f"                {bin_field}: _candidate.{bin_field}, // cmd_991, opt-in\n" if bin_field else '') +
        f"                created_by_id: actorId,\n"
        f"                creator_id: actorId,\n"
        f"                updater_id: actorId,\n"
        f"              }},\n"
        f"            }});\n"
        f"          }}\n"
        f"        }}\n"
        f"        if (_remaining > 0) {{\n"
        f"          throw new InsufficientPoolCapacityError(\n"
        f"            `Insufficient inventory for {lines_entity} line`\n"
        f"          );\n"
        f"        }}\n"
        f"      }}"
    )

    resubmit_approval = _build_approval_create_block_for_entity(
        approvable_id_expr='_existing.approvable_id',
        actor_id_expr='actorId',
        flows_var='_lineApprovalFlows',
        role_ids_var='_lineCreatorRoleIds',
        tx_var='tx',
        indent='      ',
        target_entity_name=lines_entity,
        target_id_expr='_existing.id',
    )

    # cmd_856 [変更5]: when the lines entity itself declares
    # x-approval.submit_on, resubmission never happens via this bulk
    # per-parent-update guard -- only through that line's own
    # submit_for_approval action (change 4/_build_submit_for_approval_action_code).
    # A net-zero (withdrawn or never-submitted) line's value edit here is
    # then just a plain, unrestricted edit -- the withdrawn-check/
    # resubmit-claim/new-approval_request machinery below is skipped
    # entirely, not merely gated per-line, so a value edit on a withdrawn
    # draft line can never create a second approval_request round behind
    # the submit action's back (finding C, subtask_856a).
    _lines_entity_has_submit_on = resolve_approval_submit_on(_raw_def(lines_entity, schema or {}))[0] is not None
    loop_tail = (
        ''
        if _lines_entity_has_submit_on
        else (
            f"      if (_lineDeleted || !_lineMutated || !_incoming) {{\n"
            f"        continue;\n"
            f"      }}\n"
            f"      const _lineLatestRoundRow = await tx.approval_request.findFirst({{\n"
            f"        where: {{ approvable_id: _existing.approvable_id }},\n"
            f"        orderBy: {{ created_at: 'desc' }},\n"
            f"        select: {{ round_id: true }},\n"
            f"      }});\n"
            f"      const _lineLatestRoundRequests = _lineLatestRoundRow\n"
            f"        ? await tx.approval_request.findMany({{\n"
            f"            where: {{ approvable_id: _existing.approvable_id, round_id: _lineLatestRoundRow.round_id }},\n"
            f"            select: {{ status: true }},\n"
            f"          }})\n"
            f"        : [];\n"
            f"      const _lineIsWithdrawn = _lineLatestRoundRequests.length > 0\n"
            f"        && _lineLatestRoundRequests.every((r) => r.status === 'withdrawn');\n"
            f"      if (!_lineIsWithdrawn) {{\n"
            f"        continue;\n"
            f"      }}\n"
            f"{resubmit_claim}\n"
            f"      const _lineCreator = await tx.user.findUnique({{\n"
            f"        where: {{ id: actorId }},\n"
            f"        select: {{ roles: {{ select: {{ id: true }} }} }},\n"
            f"      }});\n"
            f"      const _lineCreatorRoleIds = _lineCreator?.roles.map((r) => r.id) ?? [];\n"
            f"      const _lineApprovalFlows = await tx.approval_flow.findMany({{\n"
            f"        where: {{ entity_name: '{lines_entity}' }},\n"
            f"      }});\n"
            f"{resubmit_approval}\n"
        )
    )

    return (
        f"    // Reservation mutation guard + resubmission (ledger_transaction,\n"
        f"    // per-line -- cmd_847): a line's own net ledger allocation\n"
        f"    // gates its own value change; a withdrawn, net-zero line resubmits.\n"
        f"    const _existingLines = await tx.{lines_entity}.findMany({{\n"
        f"      where: {{ {model}_id: id }},\n"
        f"      select: {{ id: true, approvable_id: true, {line_txable_f}: true, {select_fields_str} }},\n"
        f"    }});\n"
        f"    const _incomingWithId = {lines_var}Items.filter(i => i.id);\n"
        f"    const _bridgeIds = _existingLines\n"
        f"      .map(l => l.{line_txable_f})\n"
        f"      .filter((v): v is string => v != null);\n"
        f"    const _ledgerNets = _bridgeIds.length > 0\n"
        f"      ? await tx.{ledger_entity}.groupBy({{\n"
        f"          by: ['{line_txable_f}'],\n"
        f"          where: {{ {line_txable_f}: {{ in: _bridgeIds }} }},\n"
        f"          _sum: {{ reserved_delta: true }},\n"
        f"        }})\n"
        f"      : [];\n"
        f"    const _netByBridge = new Map(_ledgerNets.map((g) => [g.{line_txable_f}, g._sum.reserved_delta ?? 0]));\n"
        f"    for (const _existing of _existingLines) {{\n"
        f"      const _lineNet = _existing.{line_txable_f} ? (_netByBridge.get(_existing.{line_txable_f}) ?? 0) : 0;\n"
        f"      const _incoming = _incomingWithId.find((i) => i.id === _existing.id);\n"
        f"      const _lineDeleted = !_incoming;\n"
        f"      const _lineMutated = _incoming !== undefined && (({line_mutated_check}));\n"
        f"      if (_lineNet > 0) {{\n"
        f"        if (_lineDeleted || _lineMutated) {{\n"
        f"          throw new ReservationMutationError('Cannot modify reservation criteria after allocation.');\n"
        f"        }}\n"
        f"        continue;\n"
        f"      }}\n"
        f"{loop_tail}"
        f"    }}"
    )


def _build_reservation_mutation_guard_delete_ledger(rc: dict, model: str) -> str:
    """Delete guard for strategy: ledger_transaction (no allocationEntity)."""
    res            = rc.get('result') or {}
    line_txable_f  = res.get('lineTransactionableField')
    if not line_txable_f:
        raise ValueError(f"x-reservation for {model!r}: result.lineTransactionableField is required")
    lines_entity   = rc.get('lines_entity') or ''

    if not lines_entity:
        return (
            f"  // Reservation mutation guard (ledger_transaction): reject delete when allocated\n"
            f"  const _allocatedCount = await prisma.{model}.count({{\n"
            f"    where: {{ id: {{ in: ids }}, {line_txable_f}: {{ not: null }} }},\n"
            f"  }});\n"
            f"  if (_allocatedCount > 0) {{\n"
            f"    throw new ReservationMutationError('Cannot delete {model} with existing reservation allocation.');\n"
            f"  }}"
        )

    return (
        f"  // Reservation mutation guard (ledger_transaction): reject delete when allocated\n"
        f"  const _allocatedCount = await prisma.{lines_entity}.count({{\n"
        f"    where: {{ {model}_id: {{ in: ids }}, {line_txable_f}: {{ not: null }} }},\n"
        f"  }});\n"
        f"  if (_allocatedCount > 0) {{\n"
        f"    throw new ReservationMutationError('Cannot delete {model} with existing reservation allocation.');\n"
        f"  }}"
    )


def _build_reservation_allocation_code(
    rc: dict, model: str, schema: dict | None = None, row_var: str = 'created',
) -> str:
    """Generate the TypeScript allocation phase for count mode reservation.

    cmd_847: row_var (default 'created') is the in-scope entity-row
    variable this allocation reads/writes against — see
    _build_ledger_reservation_allocation_code's docstring for the same
    parameter on the ledger_transaction strategy.
    """
    if rc.get('transaction_strategy') == 'ledger_transaction':
        return _build_ledger_reservation_allocation_code(rc, model, schema, row_var)
    pool        = rc.get('pool') or {}
    req         = rc.get('request') or {}
    pol         = rc.get('policy') or {}
    res         = rc.get('result') or {}

    pool_entity     = pool.get('entity')
    if not pool_entity:
        raise ValueError(f"x-reservation for {model!r}: pool.entity is required")
    pool_qty_field  = pool.get('quantityField', 'quantity')
    pool_res_field  = pool.get('reservedField', 'reserved_quantity')
    lines_prop      = rc.get('lines')  # None when no lines configured
    lines_entity    = rc.get('lines_entity') or ''
    req_qty_field   = req.get('quantityField', 'quantity')
    criteria        = req.get('criteria') or {}
    policy_order    = pol.get('orderBy') or []
    alloc_entity    = res.get('allocationEntity') or ''
    parent_field    = res.get('parentField') or f'{model}_id'
    # line_field is only meaningful when a lines entity exists
    line_field      = res.get('lineField') or (f'{lines_entity}_id' if lines_entity else None)
    pool_field      = res.get('poolField') or f'{pool_entity}_id'
    alloc_qty       = res.get('quantityField') or 'quantity'

    # Criteria where clause entries (each line has criteria fields)
    criteria_lines = [f'          {k}: _line.{v},' for k, v in criteria.items()]
    criteria_str   = '\n'.join(criteria_lines) if criteria_lines else ''

    # orderBy entries
    def _order_entry(field: str, direction: str) -> str:
        if direction == 'asc_nulls_last':
            return f"{{ {field}: {{ sort: 'asc', nulls: 'last' }} }}"
        if direction == 'desc_nulls_first':
            return f"{{ {field}: {{ sort: 'desc', nulls: 'first' }} }}"
        return f"{{ {field}: '{direction}' }}"

    order_parts: list[str] = []
    for item in policy_order:
        for field, direction in item.items():
            order_parts.append(_order_entry(field, str(direction)))
    order_str = ', '.join(order_parts)

    # Allocation row creation (optional)
    alloc_block = ''
    if alloc_entity:
        alloc_block = (
            f"          await tx.{alloc_entity}.create({{\n"
            f"            data: {{\n"
            f"              {parent_field}: {row_var}.id,\n"
            f"              {line_field}: _line.id,\n"
            f"              {pool_field}: _candidate.id,\n"
            f"              {alloc_qty}: _claim,\n"
            f"              creator_id: actorId,\n"
            f"              updater_id: actorId,\n"
            f"            }},\n"
            f"          }});\n"
        )

    has_lines = rc.get('hasLines', True)
    self_qty_field = rc.get('selfQuantityField', req_qty_field)

    lines = [
        f"    // Reservation: count mode — allocate {pool_entity} for each {lines_prop or 'request'} line",
    ]
    if lines_entity:
        lines.append(
            f"    const _reservationLines = await tx.{lines_entity}.findMany({{\n"
            f"      where: {{ {model}_id: {row_var}.id }},\n"
            f"    }});"
        )
        iter_var = '_reservationLines'
    elif not has_lines:
        # ④A: count mode without lines — treat the request entity itself as the single line
        lines.append(
            f"    const _reservationLines = [{{ ...{row_var}, {req_qty_field}: "
            f"({row_var} as Record<string, unknown>).{self_qty_field} as number }}];"
        )
        iter_var = '_reservationLines'
    else:
        iter_var = f'({row_var} as Record<string, unknown>).{lines_prop} as Record<string, unknown>[]'

    where_clause = f"          {pool_qty_field}: {{ gt: 0 }},"
    if criteria_str:
        where_clause = criteria_str + '\n' + f"          {pool_qty_field}: {{ gt: 0 }},"

    alloc_has_creator = rc.get('alloc_has_creator', True)

    # Allocation row creation (optional); line_field omitted when no lines entity;
    # creator_id/updater_id omitted when allocation entity has no such fields.
    alloc_block = ''
    if alloc_entity:
        alloc_data_entries = [f"              {parent_field}: {row_var}.id,"]
        if line_field:
            alloc_data_entries.append(f"              {line_field}: _line.id,")
        alloc_data_entries += [
            f"              {pool_field}: _candidate.id,",
            f"              {alloc_qty}: _claim,",
        ]
        if alloc_has_creator:
            alloc_data_entries += [
                f"              creator_id: actorId,",
                f"              updater_id: actorId,",
            ]
        alloc_block = (
            f"          await tx.{alloc_entity}.create({{\n"
            f"            data: {{\n"
            + '\n'.join(alloc_data_entries) + '\n'
            + f"            }},\n"
            + f"          }});\n"
        )

    # ---- NO-LINES branch: count mode without a line entity ----
    # Allocates directly from created.{req_qty_field} without iterating lines.
    if not lines_entity:
        lines = [
            f"    // Reservation: count mode — allocate {pool_entity}",
            f"    {{",
            f"      let _remaining = ({row_var} as Record<string, unknown>).{req_qty_field} as number;",
            f"      const _candidates = await tx.{pool_entity}.findMany({{",
            f"        where: {{",
            f"{where_clause}",
            f"        }},",
        ]
        if order_str:
            lines.append(f"        orderBy: [{order_str}],")
        lines += [
            f"      }});",
            f"      for (const _candidate of _candidates) {{",
            f"        if (_remaining <= 0) break;",
            f"        const _claim = Math.min(_remaining, _candidate.{pool_qty_field});",
            f"        const _claimResult = await tx.{pool_entity}.updateMany({{",
            f"          where: {{ id: _candidate.id, {pool_qty_field}: {{ gte: _claim }} }},",
            f"          data: {{",
            f"            {pool_qty_field}: {{ decrement: _claim }},",
            f"            {pool_res_field}: {{ increment: _claim }},",
            f"          }},",
            f"        }});",
            f"        if (_claimResult.count > 0) {{",
            f"          _remaining -= _claim;",
        ]
        if alloc_block:
            lines.append(alloc_block.rstrip('\n'))
        lines += [
            f"        }}",
            f"      }}",
            f"      if (_remaining > 0) {{",
            f"        throw new InsufficientPoolCapacityError(",
            f"          `Insufficient inventory for request ${{{row_var}.id}}`",
            f"        );",
            f"      }}",
            f"    }}",
        ]
        return '\n'.join(lines)

    # ---- WITH-LINES branch: count mode with a line entity ----
    lines = [
        f"    // Reservation: count mode — allocate {pool_entity} for each {lines_prop} line",
        f"    const _reservationLines = await tx.{lines_entity}.findMany({{\n"
        f"      where: {{ {model}_id: {row_var}.id }},\n"
        f"    }});",
        f"    for (const _line of _reservationLines) {{",
        f"      let _remaining = (_line as Record<string, unknown>).{req_qty_field} as number;",
        f"      const _candidates = await tx.{pool_entity}.findMany({{",
        f"        where: {{",
        f"{where_clause}",
        f"        }},",
    ]
    if order_str:
        lines.append(f"        orderBy: [{order_str}],")
    lines += [
        f"      }});",
        f"      for (const _candidate of _candidates) {{",
        f"        if (_remaining <= 0) break;",
        f"        const _claim = Math.min(_remaining, _candidate.{pool_qty_field});",
        f"        const _claimResult = await tx.{pool_entity}.updateMany({{",
        f"          where: {{ id: _candidate.id, {pool_qty_field}: {{ gte: _claim }} }},",
        f"          data: {{",
        f"            {pool_qty_field}: {{ decrement: _claim }},",
        f"            {pool_res_field}: {{ increment: _claim }},",
        f"          }},",
        f"        }});",
        f"        if (_claimResult.count > 0) {{",
        f"          _remaining -= _claim;",
    ]
    if alloc_block:
        lines.append(alloc_block.rstrip('\n'))
    lines += [
        f"        }}",
        f"      }}",
        f"      if (_remaining > 0) {{",
        f"        throw new InsufficientPoolCapacityError(",
        f"          `Insufficient inventory for line ${{(_line as Record<string, unknown>).id}}`",
        f"        );",
        f"      }}",
        f"    }}",
    ]
    return '\n'.join(lines)


def _build_item_reservation_create_code(rc: dict, parent_pascal: str) -> str:
    """Item mode (cmd_555): reserve{Entity}() previously had no caller anywhere in
    generated code, so the assertNoDuplicateReservation() check inside it never ran.
    Call reserve{Entity}Core() inline, inside add{Entity}'s own transaction, right
    after the row is created — allocation failure (no candidate / overlap) rolls the
    create back instead of leaving an unallocated row."""
    date_range = rc.get('dateRange')
    criteria = rc.get('criteria') or {}
    lines = [
        f"    await reserve{parent_pascal}Core(",
        f"      tx,",
        f"      created.id,",
    ]
    if date_range:
        start_field = date_range['startField']
        end_field = date_range['endField']
        lines.append(
            f"      {{ {start_field}: created.{start_field} as unknown as Date, "
            f"{end_field}: created.{end_field} as unknown as Date }},"
        )
    if criteria:
        lines.append(f"      {{")
        for pool_field, req_field in criteria.items():
            lines.append(f"        {pool_field}: created.{req_field},")
        lines.append(f"      }}")
    else:
        lines.append(f"      {{}}")
    lines.append(f"    );")
    return '\n'.join(lines)


def _build_item_reservation_update_check_code(rc: dict, model: str) -> str:
    """Item mode (cmd_555), dateRange only: re-validate that the *existing* allocation
    doesn't overlap another booking after this update's (possibly changed) date range —
    excluding this row's own prior reservation (excludeId), or a no-op edit that doesn't
    touch the dates would be rejected as "overlapping itself"."""
    date_range = rc.get('dateRange')
    if not date_range:
        return ''
    allocated_field = rc['allocatedField']
    start_field = date_range['startField']
    end_field = date_range['endField']
    # Update params are camelCase (e.g. checkIn), while dateRange keys are the
    # schema's snake_case field names (e.g. check_in) — must map, not reuse verbatim.
    start_var = to_camel_case(start_field)
    end_var = to_camel_case(end_field)
    return (
        f"    {{\n"
        f"      const _existingReservation = await tx.{model}.findUnique({{\n"
        f"        where: {{ id }},\n"
        f"        select: {{ {allocated_field}: true }},\n"
        f"      }});\n"
        f"      if (_existingReservation?.{allocated_field}) {{\n"
        f"        await assertNoDuplicateReservation(\n"
        f"          tx,\n"
        f"          _existingReservation.{allocated_field} as string,\n"
        f"          {{ {start_field}: {start_var}, {end_field}: {end_var} }},\n"
        f"          id\n"
        f"        );\n"
        f"      }}\n"
        f"    }}"
    )


# ---------------------------------------------------------------------------
# x-approval-lines: pre-create approval on new:false embedded line children
# ---------------------------------------------------------------------------
#
# receiving_receipt_line (and similarly-shaped line children) carry x-approval
# but are new:false — they're created only via the parent's nested-create and
# never run their own service_after_create, so approvable/approval_request
# rows never get generated for them. approvable_id is also mandatory
# (String @unique, non-null), so a create-then-UPDATE-back-fill approach
# would violate the NOT NULL constraint. Instead, one approvable is
# pre-created per line *before* the parent create, so the nested-create body
# can include approvable_id directly.
#
# purchase_per_item (x-reservation, transaction.strategy: ledger_transaction)
# has the exact same shape and gap, so helpers.schema_helpers.
# get_approval_lines_props() folds both signals into one list and this same
# pre-create/post-create pair covers both — see
# docs/knowledge/appendix/approval-flow.md §16.10.

def _resolve_approval_lines_entity(model: str, prop_name: str, schema: dict) -> str:
    """Resolve the child entity name for an x-approval-lines property.

    The parent's own definition has no properties for embedded list children
    — only the `{model}_detail` allOf view does — so entity resolution goes
    through `{model}_detail.properties.{prop_name}.items.$ref`.
    """
    props = get_detail_properties(model, schema) or {}
    prop  = props.get(prop_name, {})
    ref   = (prop.get('items') or {}).get('$ref', '')
    entity = ref.rsplit('/', 1)[-1]
    if not entity:
        raise ValueError(
            f"x-approval-lines: cannot resolve entity for {model}.{prop_name} "
            f"via {model}_detail.properties.{prop_name}.items.$ref"
        )
    return entity


def _resolve_reservation_config_from_def(entity_name: str, entity_def: dict, schema: dict) -> dict | None:
    """Mirror build_context.py's x-reservation (mode: count) resolution for
    an arbitrary entity read straight off raw schema.

    cmd_856 [変更4]: generators.py only ever receives the CURRENT entity's
    own already-resolved `reservation_config` via ctx — a lines-child's
    per-line submit-time reservation claim needs its PARENT's reservation
    config (pool/request/policy/result/ledgerDomain), which lives on a
    different entity's raw schema def than the child's own. Used by
    _find_reservation_lines_parent below; kept in lockstep with
    build_context.py's own resolution (same fields, same defaults).
    """
    xres = entity_def.get('x-reservation')
    if not xres or not isinstance(xres, dict) or xres.get('mode') != 'count':
        return None
    lines_prop = xres.get('lines')
    lines_entity = None
    if lines_prop:
        try:
            lines_entity = _resolve_approval_lines_entity(entity_name, lines_prop, schema)
        except ValueError:
            lines_entity = None
    result = xres.get('result') or {}
    return {
        'mode': 'count',
        'transaction_strategy': (xres.get('transaction') or {}).get('strategy', 'conditional_update'),
        'ledger_domain': (xres.get('transaction') or {}).get('ledgerDomain'),
        'lines': lines_prop,
        'lines_entity': lines_entity,
        'pool': xres.get('pool') or {},
        'request': xres.get('request') or {},
        'policy': xres.get('policy') or {},
        'result': result,
        'alloc_has_creator': result.get('allocationAudit', True),
        'hasLines': bool(lines_prop),
    }


def _find_reservation_lines_parent(model: str, schema: dict) -> tuple[str | None, dict | None]:
    """Find the entity whose x-reservation (mode: count, ledger_transaction)
    names `model` as its lines entity, and return (parent_name, its
    resolved reservation_config) -- cmd_856 [変更4]. (None, None) when no
    such parent exists (model is not a reservation lines-child at all)."""
    for entity_name in (schema.get('definitions') or {}):
        if entity_name.startswith('__'):
            continue
        entity_def = _raw_def(entity_name, schema)
        rc = _resolve_reservation_config_from_def(entity_name, entity_def, schema)
        if rc and rc.get('transaction_strategy') == 'ledger_transaction' and rc.get('lines_entity') == model:
            return entity_name, rc
    return None, None


def _build_approval_lines_pre_create_code(parent_def: dict, model: str, schema: dict, mode: str = 'create') -> str:
    """Pre-create one approvable per line, before the parent create/update.

    mode='create': pre-creates for every incoming line (all get nested-created).
    mode='update': pre-creates only for newly-added lines (no `id` — see
    _build_child_nested_update), since existing lines already have an
    approvable from their original creation.
    """
    props = get_approval_lines_props(parent_def, model, schema)
    if not props:
        return ''
    blocks = []
    for prop_name in props:
        child_var = safe_var_name(prop_name)
        arr_var   = f'_{child_var}ApprIds'
        if mode == 'update':
            src_var = f'_{child_var}NewItems'
            blocks.append(f"    const {src_var} = {child_var}Items.filter(f => !f.id);")
        else:
            src_var = f'{child_var}Items'
        blocks.append(
            f"    const {arr_var} = {src_var}.length > 0\n"
            f"      ? await Promise.all({src_var}.map(() => tx.approvable.create({{ data: {{}} }}).then((a) => a.id)))\n"
            f"      : [];"
        )
    return '\n'.join(blocks)


def _build_approval_create_block_for_entity(
    approvable_id_expr: str,
    actor_id_expr: str,
    flows_var: str,
    role_ids_var: str,
    tx_var: str = 'tx',
    indent: str = '  ',
    target_entity_name: str | None = None,
    target_id_expr: str | None = None,
) -> str:
    """Create approval_request(s) for ONE pre-created approvable against a
    pre-fetched, creator-role-filtered approval_flow[], then stamp
    creator_id on the approvable if any flow matched.

    Shared inner block (cmd_296 Phase2 common-helper — see
    docs/knowledge/appendix/approval-flow.md §16.10 and
    docs/knowledge/appendix/inventory-reservation-split.md §2) for:
      - _build_approval_lines_post_create_code (cmd_295 x-approval-lines):
        called once per pre-created array element, inside the caller's
        `for (const _apprId of {arr}) {...}` loop.
      - split_action_route.ts.jinja2 (cmd_296 split): called once per part,
        directly in the per-part loop — one approvable at a time, no array.

    Caller pre-fetches `flows_var` (approval_flow[] for the entity) and
    `role_ids_var` (creator's role ids) once, outside any per-approvable loop.

    cmd_413 fix: notifies every approver-role holder for each created
    approval_request via notifyApprovalRequestCreated (mirrors Trigger #2 in
    service_after_create_stub.ts.jinja2, which only covers the top-level
    single-entity afterCreate path — this shared block is the datagrid-child
    / split-action path, which never had the notify call at all). Caller
    must import notifyApprovalRequestCreated from '@/lib/_notifyApprovalRequest'.

    cmd_479 fix: `target_entity_name`/`target_id_expr`, when both given, are
    passed through to notifyApprovalRequestCreated so the notification links
    to the approvable's own detail page instead of the approval_request row
    (which has no view page). Caller must ensure the target row already
    exists (has been created/committed in `tx_var`) by the time this block
    runs, since target_id_expr is evaluated at that point.
    """
    notify_opts = f"{{ resolveOrganization: resolveApprovableOrganization, excludeUserId: {actor_id_expr} }}"
    if target_entity_name and target_id_expr:
        notify_opts = (
            f"{{\n"
            f"{indent}    resolveOrganization: resolveApprovableOrganization,\n"
            f"{indent}    excludeUserId: {actor_id_expr},\n"
            f"{indent}    targetEntityName: '{target_entity_name}',\n"
            f"{indent}    targetId: {target_id_expr},\n"
            f"{indent}  }}"
        )
    return (
        f"{indent}let _hasFlow = false;\n"
        # cmd_844: one round_id per submission -- every approval_request row
        # created below (all stages of this one round) shares this id, so
        # canSubmitForApproval/canWithdrawApproval can later fetch "all rows
        # of the current round" instead of a non-deterministic single row.
        f"{indent}const _roundId = createId();\n"
        f"{indent}for (const _flow of {flows_var}) {{\n"
        f"{indent}  if (_flow.requestor_role_id && !{role_ids_var}.includes(_flow.requestor_role_id)) {{\n"
        f"{indent}    continue;\n"
        f"{indent}  }}\n"
        f"{indent}  const _apprReq = await {tx_var}.approval_request.create({{\n"
        f"{indent}    data: {{ approvable_id: {approvable_id_expr}, approval_flow_id: _flow.id, status: 'pending', round_id: _roundId }},\n"
        f"{indent}  }});\n"
        f"{indent}  await notifyApprovalRequestCreated({tx_var}, _apprReq.id, {notify_opts});\n"
        f"{indent}  _hasFlow = true;\n"
        f"{indent}}}\n"
        f"{indent}if (_hasFlow) {{\n"
        f"{indent}  await {tx_var}.approvable.update({{\n"
        f"{indent}    where: {{ id: {approvable_id_expr} }},\n"
        f"{indent}    data: {{ creator_id: {actor_id_expr} }},\n"
        f"{indent}  }});\n"
        f"{indent}}}"
    )


def _build_split_approval_inherit_block(
    indent: str = '  ',
    target_entity_name: str | None = None,
    target_id_expr: str | None = None,
) -> str:
    """Create approval_request(s) for ONE split child, inheriting the flow IDs
    from the parent's own (pre-split) approval_request rows — unconditionally,
    with no requestor-role filter.

    cmd_439 F1 (approved Option A): a split child continues whatever approval
    flow the parent was already subject to, regardless of which role the
    split actor holds. This replaces the old creator-role-filtered lookup
    (_build_approval_create_block_for_entity) for the split path only —
    that function is still used unchanged for x-approval-lines
    (_build_approval_lines_post_create_code), where filtering by the
    creator's role remains correct.

    Caller must define `_parentARFlowIds` (the parent's approval_request
    approval_flow_id list) once, outside the per-part loop, and a
    `childApprovable` var inside it. Caller must import
    notifyApprovalRequestCreated from '@/lib/_notifyApprovalRequest'.

    cmd_479 fix: see `_build_approval_create_block_for_entity` docstring —
    same `target_entity_name`/`target_id_expr` contract. The split route
    must create the child entity row (and know its id) BEFORE this block
    runs, since the old ordering (notify before the child row existed) can
    never resolve a target.
    """
    notify_opts = '{ resolveOrganization: resolveApprovableOrganization, excludeUserId: userId }'
    if target_entity_name and target_id_expr:
        notify_opts = (
            f"{{\n"
            f"{indent}    resolveOrganization: resolveApprovableOrganization,\n"
            f"{indent}    excludeUserId: userId,\n"
            f"{indent}    targetEntityName: '{target_entity_name}',\n"
            f"{indent}    targetId: {target_id_expr},\n"
            f"{indent}  }}"
        )
    return (
        # cmd_844: the split child is a brand new approvable, so its
        # inherited flows form a fresh round of their own (see
        # _build_approval_create_block_for_entity's round_id doc).
        f"{indent}const _roundId = createId();\n"
        f"{indent}for (const _flowId of _parentARFlowIds) {{\n"
        f"{indent}  const _apprReq = await tx.approval_request.create({{\n"
        f"{indent}    data: {{ approvable_id: childApprovable.id, approval_flow_id: _flowId, status: 'pending', round_id: _roundId }},\n"
        f"{indent}  }});\n"
        f"{indent}  await notifyApprovalRequestCreated(tx, _apprReq.id, {notify_opts});\n"
        f"{indent}}}\n"
        f"{indent}if (_parentARFlowIds.length > 0) {{\n"
        f"{indent}  await tx.approvable.update({{\n"
        f"{indent}    where: {{ id: childApprovable.id }},\n"
        f"{indent}    data: {{ creator_id: userId }},\n"
        f"{indent}  }});\n"
        f"{indent}}}"
    )


def _build_approval_lines_per_line_reservation_code(
    rc: dict, model: str, schema: dict | None,
    line_var: str = '_apprTargetRow',
    target_id_var: str = '_apprTargetId',
    child_var: str = '',
) -> str:
    """Reservation claim for a single already-created line row.

    cmd_871: companion to _build_approval_lines_post_create_code's new
    value-checked submit_on branch — when a line is created directly in its
    submit_on state (e.g. purchase_per_item with status: 'pending'), the
    reservation claim must fire in the *same* edge as the approval_request,
    exactly like _build_approval_edge_trigger_create_code already does for
    an entity that reserves against itself. This is the lines-entity
    equivalent, adapted from _build_ledger_reservation_allocation_code's
    lines-case claim_body (L1386-1598) for a single row already resolved by
    the caller instead of a `for (const _line of _reservationLines)` loop
    over the whole set.

    Only strategy: ledger_transaction is supported — the caller only wires
    this in for that strategy (see change_c_call_sites in the design
    report); any other strategy reaching here is a caller bug.

    bridge_var is namespaced by child_var (`_resBridge_{child_var}`) to
    avoid colliding with the sibling `bridge` local inside
    _build_ledger_reservation_allocation_code's own generated block, and
    with any other lines prop's per-line block generated alongside this one
    in the same for-loop scope.
    """
    if rc.get('transaction_strategy') != 'ledger_transaction':
        raise ValueError(
            "_build_approval_lines_per_line_reservation_code: only "
            f"transaction_strategy 'ledger_transaction' is supported, got "
            f"{rc.get('transaction_strategy')!r}"
        )

    pool = rc.get('pool') or {}
    req  = rc.get('request') or {}
    pol  = rc.get('policy') or {}
    res  = rc.get('result') or {}

    domain_key = rc.get('ledger_domain')
    if not domain_key:
        raise ValueError(
            f"x-reservation for {model!r}: transaction.ledgerDomain is required (OD-1)"
        )
    _domain = resolve_ledger_domain(schema or {}, domain_key)
    pool_entity             = _domain['pool']
    ledger_entity           = _domain['ledger']
    transactionable_entity  = _domain['transactionable']
    item_field       = _domain['item_field']
    location_field   = _domain['location_field']
    lot_field        = _domain['lot_field']
    expiration_field = _domain['expiration_field']

    pool_qty_field = pool.get('quantityField', 'quantity')
    pool_res_field = pool.get('reservedField', 'reserved_quantity')
    req_qty_field  = req.get('quantityField', 'quantity')
    criteria       = req.get('criteria') or {}
    policy_order   = pol.get('orderBy') or []
    line_txable_f  = res.get('lineTransactionableField')
    if not line_txable_f:
        raise ValueError(
            f"x-reservation for {model!r}: result.lineTransactionableField is required (OD-1)"
        )
    lines_entity = rc.get('lines_entity') or model

    def _order_entry(field: str, direction: str) -> str:
        if direction == 'asc_nulls_last':
            return f"{{ {field}: {{ sort: 'asc', nulls: 'last' }} }}"
        if direction == 'desc_nulls_first':
            return f"{{ {field}: {{ sort: 'desc', nulls: 'first' }} }}"
        return f"{{ {field}: '{direction}' }}"

    order_parts: list[str] = []
    for item in policy_order:
        for field, direction in item.items():
            order_parts.append(_order_entry(field, str(direction)))
    order_str = ', '.join(order_parts)

    criteria_lines = [f'            {k}: {line_var}.{v},' for k, v in criteria.items()]
    criteria_str   = '\n'.join(criteria_lines) if criteria_lines else ''
    where_clause = f"            {pool_qty_field}: {{ gt: 0 }},"
    if criteria_str:
        where_clause = criteria_str + '\n' + where_clause

    bridge_var = f'_resBridge_{child_var}'

    claim_body = (
        f"          const _candidates = await tx.{pool_entity}.findMany({{\n"
        f"            where: {{\n"
        f"{where_clause}\n"
        f"            }},\n"
        + (f"            orderBy: [{order_str}],\n" if order_str else '') +
        f"          }});\n"
        f"          const {bridge_var} = await tx.{transactionable_entity}.create({{ data: {{}} }});\n"
        f"          for (const _candidate of _candidates) {{\n"
        f"            if (_remaining <= 0) break;\n"
        f"            const _available = _candidate.{pool_qty_field} - _candidate.{pool_res_field};\n"
        f"            if (_available <= 0) continue;\n"
        f"            const _claim = Math.min(_remaining, _available);\n"
        f"            const _claimResult = await tx.{pool_entity}.updateMany({{\n"
        f"              where: {{ id: _candidate.id, {pool_res_field}: {{ lte: _candidate.{pool_qty_field} - _claim }} }},\n"
        f"              data: {{ {pool_res_field}: {{ increment: _claim }} }}, // O-4: quantity unchanged on reserve\n"
        f"            }});\n"
        f"            if (_claimResult.count > 0) {{\n"
        f"              _remaining -= _claim;\n"
        f"              await tx.{ledger_entity}.create({{\n"
        f"                data: {{\n"
        f"                  {line_txable_f}: {bridge_var}.id,\n"
        f"                  event_type: 'reserve',\n"
        f"                  quantity_delta: 0,\n"
        f"                  reserved_delta: _claim,\n"
        f"                  {item_field}: _candidate.{item_field},\n"
        f"                  {location_field}: _candidate.{location_field},\n"
        f"                  {lot_field}: _candidate.{lot_field},\n"
        f"                  {expiration_field}: _candidate.{expiration_field},\n"
        f"                  created_by_id: actorId,\n"
        f"                  creator_id: actorId,\n"
        f"                  updater_id: actorId,\n"
        f"                }},\n"
        f"              }});\n"
        f"            }}\n"
        f"          }}\n"
        f"          if (_remaining > 0) {{\n"
        f"            throw new InsufficientPoolCapacityError(\n"
        f"              `Insufficient inventory for {lines_entity} line`\n"
        f"            );\n"
        f"          }}\n"
    )

    return (
        f"        {{\n"
        f"          let _remaining = ({line_var} as Record<string, unknown>).{req_qty_field} as number;\n"
        f"{claim_body}"
        f"          await tx.{lines_entity}.update({{\n"
        f"            where: {{ id: {target_id_var} }},\n"
        f"            data: {{\n"
        f"              {line_txable_f}: {bridge_var}.id,\n"
        f"            }},\n"
        f"          }});\n"
        f"        }}"
    )


def _build_approval_lines_post_create_code(
    parent_def: dict, model: str, schema: dict,
    reservation_config: dict | None = None,
) -> str:
    """Create approval_request(s) for each pre-created line approvable.

    Mirrors the per-child approval body in
    _build_ledger_reservation_allocation_code (creator-role-filtered
    approval_flow lookup, one approval_request per matching flow, then stamp
    creator_id on the approvable). Used for both the create and update flow —
    the caller passes a different `_{child_var}ApprIds` population for each
    (all lines vs. only newly-added lines).

    cmd_856 [変更1]: when the lines entity itself declares
    `x-approval.submit_on` (e.g. purchase_per_item), the line is created in
    a draft state and must NOT be submitted for approval at creation time —
    submission happens later via that entity's own submit_for_approval
    action (see _build_submit_for_approval_action_code / change 4). The
    approvable itself is still pre-created (_build_approval_lines_pre_create_code
    — unaffected, approvable_id stays NOT NULL), only the approval_request
    creation loop is skipped here.
    """
    props = get_approval_lines_props(parent_def, model, schema)
    if not props:
        return ''
    blocks = []
    for prop_name in props:
        child_var    = safe_var_name(prop_name)
        arr_var      = f'_{child_var}ApprIds'
        lines_entity = _resolve_approval_lines_entity(model, prop_name, schema)
        lines_raw_def = _raw_def(lines_entity, schema or {})
        lines_submit_on_field, lines_submit_on_value = resolve_approval_submit_on(lines_raw_def)
        if lines_submit_on_field is not None:
            # cmd_871: a submit_on declaration on the lines entity no
            # longer means "always skip" (that made a line created directly
            # in its submit_on state — e.g. purchase_per_item with
            # status: 'pending' — submit for approval without ever being
            # asked to). Check the actual value instead: a draft-state line
            # (submit_on not matched) still skips exactly as before; a line
            # created already in its submit_on state fires approval_request
            # creation AND (when this prop reserves) the reservation claim,
            # in the same edge as _build_approval_edge_trigger_create_code
            # already does for a self-reserving entity.
            _so_flows_var    = f'_{child_var}ApprFlows'
            _so_creator_var  = f'_{child_var}Creator'
            _so_role_ids_var = f'_{child_var}CreatorRoleIds'
            _so_inner = _build_approval_create_block_for_entity(
                approvable_id_expr='_apprId',
                actor_id_expr='actorId',
                flows_var=_so_flows_var,
                role_ids_var=_so_role_ids_var,
                tx_var='tx',
                indent='        ',
                target_entity_name=lines_entity,
                target_id_expr='_apprTargetId',
            )
            _value_check = _ts_literal(lines_submit_on_value)
            # select: id + the submit_on field + (when this prop reserves)
            # every field the reservation claim reads off the line row.
            _select_fields = {'id': True, lines_submit_on_field: True}
            if reservation_config is not None:
                _req_qty_field = (reservation_config.get('request') or {}).get('quantityField', 'quantity')
                _select_fields[_req_qty_field] = True
                for _criteria_val_field in ((reservation_config.get('request') or {}).get('criteria') or {}).values():
                    _select_fields[_criteria_val_field] = True
            _select_str = ', '.join(f'{f}: true' for f in _select_fields)
            _res_block = ''
            if reservation_config is not None:
                _res_block = _build_approval_lines_per_line_reservation_code(
                    reservation_config, model, schema,
                    line_var='_apprTargetRow',
                    target_id_var='_apprTargetId',
                    child_var=child_var,
                )
            blocks.append(
                f"    if ({arr_var}.length > 0) {{\n"
                f"      const {_so_flows_var} = await tx.approval_flow.findMany({{\n"
                f"        where: {{ entity_name: '{lines_entity}' }},\n"
                f"      }});\n"
                f"      const {_so_creator_var} = await tx.user.findUnique({{\n"
                f"        where: {{ id: actorId }},\n"
                f"        select: {{ roles: {{ select: {{ id: true }} }} }},\n"
                f"      }});\n"
                f"      const {_so_role_ids_var} = {_so_creator_var}?.roles.map((r) => r.id) ?? [];\n"
                f"      for (const _apprId of {arr_var}) {{\n"
                f"        const _apprTargetRow = await tx.{lines_entity}.findFirst({{\n"
                f"          where: {{ approvable_id: _apprId }},\n"
                f"          select: {{ {_select_str} }},\n"
                f"        }});\n"
                f"        const _apprTargetId = _apprTargetRow?.id;\n"
                f"        if (_apprTargetRow?.{lines_submit_on_field} !== {_value_check}) continue;\n"
                f"{_so_inner}\n"
                + (f"{_res_block}\n" if _res_block else '') +
                f"      }}\n"
                f"    }}"
            )
            continue
        flows_var    = f'_{child_var}ApprFlows'
        creator_var  = f'_{child_var}Creator'
        role_ids_var = f'_{child_var}CreatorRoleIds'
        inner = _build_approval_create_block_for_entity(
            approvable_id_expr='_apprId',
            actor_id_expr='actorId',
            flows_var=flows_var,
            role_ids_var=role_ids_var,
            tx_var='tx',
            indent='        ',
            target_entity_name=lines_entity,
            target_id_expr='_apprTargetId',
        )
        blocks.append(
            f"    if ({arr_var}.length > 0) {{\n"
            f"      const {flows_var} = await tx.approval_flow.findMany({{\n"
            f"        where: {{ entity_name: '{lines_entity}' }},\n"
            f"      }});\n"
            f"      const {creator_var} = await tx.user.findUnique({{\n"
            f"        where: {{ id: actorId }},\n"
            f"        select: {{ roles: {{ select: {{ id: true }} }} }},\n"
            f"      }});\n"
            f"      const {role_ids_var} = {creator_var}?.roles.map((r) => r.id) ?? [];\n"
            f"      for (const _apprId of {arr_var}) {{\n"
            # cmd_479: the line row was already created (nested under the
            # parent's own create) by the time this post-create code runs —
            # look it up by its approvable_id so the notification can link
            # to the line's own detail page instead of the approval_request.
            f"        const _apprTargetRow = await tx.{lines_entity}.findFirst({{\n"
            f"          where: {{ approvable_id: _apprId }},\n"
            f"          select: {{ id: true }},\n"
            f"        }});\n"
            f"        const _apprTargetId = _apprTargetRow?.id;\n"
            f"{inner}\n"
            f"      }}\n"
            f"    }}"
        )
    return '\n'.join(blocks)


def approval_lockdown_context(ctx: dict, schema: dict | None) -> dict:
    """cmd_846(c): post-approval edit/delete/invalidate lockdown.

    Locked values for the submit_on field: its own submit_on value
    (submitted/pending review) and on_approved.set_fields' value for that
    same field (approved) -- a non-terminal on_rejected/on_withdrawn value
    is deliberately NOT locked (846b amendment: "non-terminal rejection/
    withdrawal is not 'submitted after approval'", so the ordinary edit
    path -- including editing status back to submit_on's value to
    resubmit, #423/§16.4 -- must stay open in that state).

    Gated the same way approval_edge_trigger_update_code above is gated
    (has_approvable_bridge, read off ctx['one_to_one_rels'] which is
    already resolved per-VIEW, not per-model) -- a proxy view sharing the
    same Prisma model but not itself declaring the approvable one-to-one_
    bridge relationship gets no guard, matching 846b §一 (never key
    lockdown off Prisma model name) and the pre-existing cmd_534 escape-
    hatch precedent for this exact class of proxy-view entity.

    Returns {} (no guard files, no call sites wired) for any entity
    without both an approvable bridge and a declared submit_on -- there is
    no "submitted" state to lock against.
    """
    model  = ctx['model']
    approvable_rel = next(
        (r for r in ctx.get('one_to_one_rels', []) if r.get('target') == 'approvable'),
        None,
    )
    if approvable_rel is None or not schema:
        return {}
    raw_def = _raw_def(model, schema)
    lockdown_field, _submit_on_value = resolve_approval_submit_on(raw_def)
    if lockdown_field is None:
        return {}
    freeze_values = derive_post_decision_freeze_values(raw_def)
    locked_values = freeze_values.get(lockdown_field, [])
    locked_values_ts = '[' + ', '.join(_ts_literal(v) for v in locked_values) + ']'
    return {
        'lockdown_field': lockdown_field,
        'lockdown_locked_values_ts': locked_values_ts,
        'has_edit_guard': bool(ctx.get('can_update')),
        'has_delete_guard': bool(ctx.get('can_delete')),
        'has_invalidate_guard': bool(ctx.get('can_invalidate')),
    }


def capabilities_context(ctx: dict) -> dict:
    """Row-level capability endpoint
    (GET /api/{entity}/[id]/capabilities, see the AI-agent-integration
    design doc's Stage 1 scope item (b)). Resolves the one piece of
    relationship metadata the template itself cannot derive -- the
    approvable bridge's own FK prop name -- so
    api_capabilities_route.ts.jinja2 can call the SAME already-generated
    judgment functions every other entry point already calls
    (assertEditAllowed/assertDeleteAllowed from edit_guard.ts/
    delete_guard.ts, assertTransitionAllowed from state_transitions.ts,
    canSubmitForApproval/canWithdrawApproval from submit_predicate.ts,
    assertApprovalOrder from order-check.ts, hasOnWithdrawn from
    on_withdrawn_dispatch.ts) rather than re-deriving any of their
    judgments. No new judgment logic lives here or in the template --
    only wiring to reach the existing convergence points, per the design
    doc's anti-pattern warning against a parallel, divergent "agent API"
    code path.

    Mirrors approval_lockdown_context()'s own approvable-bridge lookup
    immediately above (same ctx['one_to_one_rels'] scan, same target
    'approvable' match) rather than depending on that function's return
    value -- capabilities_context() must also work standalone for a
    can_view entity that has neither has_edit_guard nor has_delete_guard
    (i.e. can_update/can_delete both false), a case
    approval_lockdown_context() itself would still resolve the bridge
    for, but whose has_edit_guard/has_delete_guard come out False for an
    unrelated reason (no update/delete route at all) -- the two
    functions answer different questions from the same relationship fact
    and must not be collapsed into one call.
    """
    approvable_rel = next(
        (r for r in ctx.get('one_to_one_rels', []) if r.get('target') == 'approvable'),
        None,
    )
    return {
        'has_approvable_bridge': approvable_rel is not None,
        'approvable_fk': approvable_rel['prop_name'] if approvable_rel else None,
    }


def _ts_literal(value: object) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _build_approval_edge_trigger_create_code(
    approvable_rel: dict,
    parent: str,
    submit_on_field: str | None,
    submit_on_value: object,
    reservation_code: str = '',
) -> str:
    """CREATE-time edge trigger (cmd_818 GROUP A2): the row's initial state
    counts as an edge from "no row" (null) into whatever submit_on requires
    -- so a matching initial value fires exactly like a later transition
    would. No submit_on declared: fires unconditionally (default_behavior_
    no_submit_on -- the pre-cmd_818 afterCreate behaviour this replaces).
    The _pendingGuard check enforces the invariant that at most one open
    flow may exist at a time, identically on both the create and update
    trigger paths.

    cmd_847: reservation_code (has_reservation AND has_submit_on only) is
    the allocation phase, built with row_var='created' since this whole
    block runs after add{Parent}'s own tx.model.create() -- it is placed
    inside the same !_pendingGuard branch as the approval_request creation
    it's paired with, so a row created directly in its submit_on state
    both submits AND reserves in the same edge, exactly once.
    """
    approvable_var = approvable_rel['relation_name']
    inner = _build_approval_create_block_for_entity(
        approvable_id_expr=f'{approvable_var}.id',
        actor_id_expr='actorId',
        flows_var='_approvalFlows',
        role_ids_var='_creatorRoleIds',
        tx_var='tx',
        indent='        ',
        target_entity_name=parent,
        target_id_expr='created.id',
    )
    body = (
        f"      const _pendingGuard = await tx.approval_request.findFirst({{\n"
        f"        where: {{ approvable_id: {approvable_var}.id, status: 'pending' }},\n"
        f"      }});\n"
        f"      if (!_pendingGuard) {{\n"
        + (f"{reservation_code}\n" if reservation_code else '') +
        f"        const _creator = await tx.user.findUnique({{\n"
        f"          where: {{ id: actorId }},\n"
        f"          select: {{ roles: {{ select: {{ id: true }} }} }},\n"
        f"        }});\n"
        f"        const _creatorRoleIds = _creator?.roles.map((r) => r.id) ?? [];\n"
        f"        const _approvalFlows = await tx.approval_flow.findMany({{\n"
        f"          where: {{ entity_name: '{parent}' }},\n"
        f"        }});\n"
        f"{inner}\n"
        # cmd_923b: post-submit side effect hook, in-tx -- fires once per
        # submit event regardless of how many approval_flow rows `inner`
        # created above.
        f"        await afterSubmit(tx, created.id, {approvable_var}.id);\n"
        f"      }}"
    )
    if submit_on_field is None:
        # No submit_on declared: unconditional (edge from null -> any).
        return f"    {{\n{body}\n    }}"
    cond = f"created.{submit_on_field} === {_ts_literal(submit_on_value)}"
    return f"    if ({cond}) {{\n{body}\n    }}"


def _build_approval_edge_trigger_update_code(
    approvable_rel: dict,
    parent: str,
    model: str,
    submit_on_field: str,
    submit_on_value: object,
    reservation_code: str = '',
) -> str:
    """UPDATE-time edge trigger (cmd_818 GROUP A2): fires only on the exact
    transition previous != submit_on -> new === submit_on (an EDGE, not a
    level check -- a status that is already submit_on and gets some other
    field edited must NOT re-fire). Only emitted when submit_on is
    declared -- with no declared target value there is no transition to
    detect on update (the create-time no-submit_on default has no
    update-time analogue).

    cmd_826/cmd_825: the eligibility check is a POSITIVE predicate over the
    approvable's current approval_request ROUND (cmd_844: every stage's row
    from the most recent submission -- a single "latest row" is not
    well-defined once a multistage flow can create more than one row per
    submission, see submit_predicate.ts's module doc), not the old negative
    "!_pendingGuard" ("no pending request exists") check. The old negative
    form only ever asked "is anything pending right now" -- so anything
    NOT pending (approved, terminal-rejected, no request at all) silently
    passed, including two states that must never re-fire: an already-
    approved request, and a terminal-rejected one (#423's own commit
    message named this exact gap). A new approval_request round may be
    created only when the CURRENT round is:
      (A) absent entirely (never submitted before), or
      (B) fully resolved to 'rejected'/'withdrawn' rows with no row still
          'pending', 'approved', or 'terminal_rejected' (canSubmitForApproval
          reads 'terminal_rejected' directly off each row's own status now,
          not a generation-time boolean -- terminal-ness stays a
          schema-time fact server-side via deps.isTerminalReject, but the
          eligibility predicate itself no longer needs it as a separate
          argument).
    This also means a terminal entity's "cannot resubmit" guarantee no
    longer depends on the consumer schema separately disabling edit for
    that entity: every terminal entity in every shipped schema happened to
    declare edit:false, but nothing forced that correlation -- an editable
    terminal entity was silently exploitable before this change.

    cmd_847: reservation_code (has_reservation AND has_submit_on only) is
    the allocation phase, built with row_var='updated' (the full row
    tx.model.update() just returned, in scope here). Placed inside the
    same _canCreate branch as the approval_request creation it's paired
    with -- reservation happens exactly when a fresh round is actually
    created, not on every submit_on-value PUT."""
    approvable_fk = approvable_rel['prop_name']
    inner = _build_approval_create_block_for_entity(
        approvable_id_expr='_prevApprovableId',
        actor_id_expr='actorId',
        flows_var='_approvalFlows',
        role_ids_var='_creatorRoleIds',
        tx_var='tx',
        indent='          ',
        target_entity_name=parent,
        target_id_expr='id',
    )
    lit = _ts_literal(submit_on_value)
    return (
        f"    if (_prevRow && _prevRow.{submit_on_field} !== {lit} "
        f"&& updated.{submit_on_field} === {lit}) {{\n"
        # cmd_836: _prevRow widened (cmd_834) from a narrow findUnique select
        # (which gave this field its exact column type) to
        # `Record<string, unknown> | null` -- every field read off it now
        # needs an explicit cast at first use. Caught by app-template's
        # broader schema (leave_request/maintenance_ticket/
        # approval_edit_terminal_test), not by this repo's own dogfood
        # schema, which has no x-approval edge-trigger entity exercising
        # this exact assignment context.
        f"      const _prevApprovableId = _prevRow.{approvable_fk} as string;\n"
        # cmd_844: two-step round lookup -- find the latest row (any tied
        # created_at is fine here, since every row of a round shares the
        # same round_id), then fetch every row sharing that round_id.
        f"      const _latestRoundRow = await tx.approval_request.findFirst({{\n"
        f"        where: {{ approvable_id: _prevApprovableId }},\n"
        f"        orderBy: {{ created_at: 'desc' }},\n"
        f"        select: {{ round_id: true }},\n"
        f"      }});\n"
        f"      const _latestRoundRequests = _latestRoundRow\n"
        f"        ? await tx.approval_request.findMany({{\n"
        f"            where: {{ approvable_id: _prevApprovableId, round_id: _latestRoundRow.round_id }},\n"
        f"            select: {{ status: true }},\n"
        f"          }})\n"
        f"        : [];\n"
        # cmd_841 ruling_4: this positive predicate used to be inlined here
        # (the exact boolean expression this call replaced -- see git
        # history) and separately, informally, in ApprovalSection.tsx's
        # submit-button visibility check. Both now call the same
        # hand-written canSubmitForApproval() (lib/approval_request/
        # submit_predicate.ts) so the screen and the write path can never
        # drift apart.
        f"      const _canCreate = canSubmitForApproval(_latestRoundRequests);\n"
        f"      if (_canCreate) {{\n"
        + (f"{reservation_code}\n" if reservation_code else '') +
        f"        const _creator = await tx.user.findUnique({{\n"
        f"          where: {{ id: actorId }},\n"
        f"          select: {{ roles: {{ select: {{ id: true }} }} }},\n"
        f"        }});\n"
        f"        const _creatorRoleIds = _creator?.roles.map((r) => r.id) ?? [];\n"
        f"        const _approvalFlows = await tx.approval_flow.findMany({{\n"
        f"          where: {{ entity_name: '{parent}' }},\n"
        f"        }});\n"
        f"{inner}\n"
        # cmd_923b: post-submit side effect hook, in-tx -- symmetric to the
        # create-time edge trigger (_build_approval_edge_trigger_create_code).
        f"        await afterSubmit(tx, id, _prevApprovableId);\n"
        f"      }}\n"
        f"    }}"
    )


def _build_submit_for_approval_authz_code(
    parent: str,
    model: str,
    should_filter_by_org: bool,
    org_relationship_optional: bool,
    item_context_select: str,
    permission_op: str = 'update',
) -> str:
    """Authorization step of the submit action, emitted BEFORE the
    transaction (inside the action's try, so an AppError becomes an
    ActionFailure)."""
    # Same gate as the ordinary edit path (upsert<E>): before anything is
    # judged, the actor needs UPDATE permission on this row, organization and
    # creator/assignee scope included. A row outside the actor's organizations
    # is answered exactly like a row that does not exist. permission_op is
    # 'update' unless the schema disabled edit (see service_context).
    if should_filter_by_org:
        _org_where = (
            "OR: [{ organization_id: { in: _orgIds } }, { organization_id: null }]"
            if org_relationship_optional
            else "organization_id: { in: _orgIds }"
        )
        _lookup = (
            f"    const _orgIds = (await getAssociatedOrganizations(actorId)).map((o) => o.id);\n"
            f"    const _existing = await prisma.{model}.findFirst({{ where: {{ id, {_org_where} }}, select: {item_context_select} }});\n"
        )
    else:
        _lookup = f"    const _existing = await prisma.{model}.findUnique({{ where: {{ id }}, select: {item_context_select} }});\n"
    return (
        _lookup
        + f"    if (!_existing) throw new AppError('NOT_FOUND', 'Not found');\n"
        + f"    await requireRecordPermission('{parent}', '{permission_op}', _existing, actorId);\n"
    )


def _build_submit_for_approval_action_code(
    approvable_fk: str,
    parent: str,
    model: str,
    submit_on_field: str,
    submit_on_value: object,
    reservation_code: str = '',
) -> str:
    """cmd_841 ruling_4: the explicit "(re)submit" server action body, for
    entities that need a submission path independent of an ordinary edit
    (edit: false entities cannot reach x-approval.submit_on's target value
    through a PUT at all -- see submit_for_approval.ts.jinja2's docstring).

    Reuses the same positive-predicate guard as
    _build_approval_edge_trigger_update_code (canSubmitForApproval, cmd_844
    round-based query) and the same approval_request-creation block
    (_build_approval_create_block_for_entity) the edge triggers use --
    "submit" is just a third way to reach the submit_on transition, not a
    parallel mechanism with its own rules.

    cmd_847: reservation_code (has_reservation AND has_submit_on only) is
    the allocation phase, built with row_var='row'.

    cmd_923b: the initial select always fetches the full row now (previously
    narrowed to `{approvable_fk: true}` unless reservation_code needed more)
    -- validateCustomRules below needs the pre-write row as `prevRow`, the
    same contract service_validation.ts's validateOnUpdate already honors.
    A wider select than reservation_code alone required is a strict superset,
    so this is a no-op for entities that were already fetching the full row.
    """
    inner = _build_approval_create_block_for_entity(
        approvable_id_expr=f'row.{approvable_fk}',
        actor_id_expr='actorId',
        flows_var='_approvalFlows',
        role_ids_var='_creatorRoleIds',
        tx_var='tx',
        indent='    ',
        target_entity_name=parent,
        target_id_expr='id',
    )
    lit = _ts_literal(submit_on_value)
    return (
        f"    const row = await tx.{model}.findUniqueOrThrow({{\n"
        f"      where: {{ id }},\n"
        f"    }});\n"
        f"    const _latestRoundRow = await tx.approval_request.findFirst({{\n"
        f"      where: {{ approvable_id: row.{approvable_fk} }},\n"
        f"      orderBy: {{ created_at: 'desc' }},\n"
        f"      select: {{ round_id: true }},\n"
        f"    }});\n"
        f"    const _latestRoundRequests = _latestRoundRow\n"
        f"      ? await tx.approval_request.findMany({{\n"
        f"          where: {{ approvable_id: row.{approvable_fk}, round_id: _latestRoundRow.round_id }},\n"
        f"          select: {{ status: true }},\n"
        f"        }})\n"
        f"      : [];\n"
        f"    if (!canSubmitForApproval(_latestRoundRequests)) {{\n"
        f"      return;\n"
        f"    }}\n"
        # cmd_923b: submit_for_approval previously wrote directly
        # via tx.model.update() below with no validation at all -- the only
        # write path in the generator that skipped validateCustomRules
        # entirely. Routes through the SAME hook add{Parent}/update{Parent}
        # already call (service_validation.ts's socket), rather than
        # inventing a parallel one -- `data` here is just the single field
        # this action actually writes, matching what the caller submitted.
        f"    await validateCustomRules(tx, {{ {submit_on_field}: {lit} }}, id, row as unknown as Record<string, unknown>, actorId);\n"
        f"    await tx.{model}.update({{\n"
        f"      where: {{ id }},\n"
        f"      data: {{ {submit_on_field}: {lit} }},\n"
        f"    }});\n"
        + (f"{reservation_code}\n" if reservation_code else '') +
        f"    const _creator = await tx.user.findUnique({{\n"
        f"      where: {{ id: actorId }},\n"
        f"      select: {{ roles: {{ select: {{ id: true }} }} }},\n"
        f"    }});\n"
        f"    const _creatorRoleIds = _creator?.roles.map((r) => r.id) ?? [];\n"
        f"    const _approvalFlows = await tx.approval_flow.findMany({{\n"
        f"      where: {{ entity_name: '{parent}' }},\n"
        f"    }});\n"
        f"{inner}\n"
        # cmd_923b: post-submit side effect hook, in-tx -- symmetric to the
        # create/update edge triggers.
        f"    await afterSubmit(tx, id, row.{approvable_fk});"
    )


def service_context(ctx: dict, schema: dict | None = None) -> dict:
    parent                  = ctx['parent']
    parent_def              = _raw_def(parent, schema) if schema else {}
    model                   = ctx['model']
    parent_pascal           = ctx['parent_pascal']
    can_create              = ctx['can_create']
    can_update              = ctx['can_update']
    can_delete              = ctx['can_delete']
    non_comment_ch          = ctx['non_comment_ch']
    snapshot_field_mappings = ctx['snapshot_field_mappings']
    snapshot_child_mappings = ctx['snapshot_child_mappings']
    snapshot_include_props  = ctx['snapshot_include_props']
    parent_params_with_types = ctx['parent_params_with_types']
    child_params_for_add    = ctx['child_params_for_add']
    child_params_for_update = ctx['child_params_for_update']
    has_assignee_id         = ctx.get('has_assignee_id', False)
    child_assignee_notify_create_code = ctx.get('child_assignee_notify_create_code', '')
    child_assignee_notify_update_code = ctx.get('child_assignee_notify_update_code', '')
    # cmd_846(c): post-approval edit/delete lockdown -- see
    # approval_lockdown_context(), already merged into ctx by generate.py.
    has_edit_guard          = bool(ctx.get('has_edit_guard'))
    has_delete_guard        = bool(ctx.get('has_delete_guard'))
    lockdown_field          = ctx.get('lockdown_field')
    is_audited              = ctx.get('is_audited', False)
    invalidates_permission_cache = bool(ctx.get('invalidates_permission_cache'))
    invalidates_api_key_cache = bool(ctx.get('invalidates_api_key_cache')) and can_delete
    should_filter_by_org    = bool(ctx.get('should_filter_by_org'))
    org_id_client_writable  = bool(ctx.get('org_id_client_writable'))
    fk_write_checks         = ctx.get('fk_write_checks') or []
    child_fk_check_create   = ctx.get('child_fk_check_create') or ''
    child_fk_check_update   = ctx.get('child_fk_check_update') or ''
    is_self_only            = bool(ctx.get('is_self_only'))
    reservation_config      = ctx.get('reservation_config')
    has_reservation         = bool(reservation_config and reservation_config.get('mode') == 'count')
    has_item_reservation    = bool(reservation_config and reservation_config.get('mode') == 'item')
    has_item_daterange      = has_item_reservation and bool(reservation_config.get('dateRange'))
    server_value_override_fields = ctx.get('server_value_override_fields') or []

    # cmd_818 GROUP A/C: approval_request creation moves from the
    # write-once afterCreate stub into an edge-trigger block emitted
    # directly here, firing on both add{Parent} (create) and
    # update{Parent} (the submit_on transition). has_approvable_bridge is
    # read off ctx['one_to_one_rels'] (auto-create OTO rels) rather than
    # parent_def, since a proxy view's raw entity may differ from parent
    # (_raw_def(parent, ...) resolves the wrong def for those -- the raw
    # x-approval declaration must be read via model, not parent).
    approvable_rel = next(
        (r for r in ctx.get('one_to_one_rels', []) if r.get('target') == 'approvable'),
        None,
    )
    has_approvable_bridge = approvable_rel is not None
    approval_edge_trigger_create_code = ''
    approval_edge_trigger_update_code = ''
    submit_for_approval_action_code = ''
    # Coarse permission, chosen with the SAME formula the grant-all-permissions
    # gate and the split route use: update when edit is enabled, else create
    # when new is enabled, else read. A permission the schema disabled can never
    # be assigned, so requiring it would lock every caller out.
    _submit_permission_op = 'update'
    if schema:
        _submit_grants = _seed_entity_grant_flags(parent, schema.get('definitions', {}), True)
        _submit_permission_op = next(
            (op for op in ('update', 'create', 'read') if _submit_grants[op]), 'read'
        )
    submit_for_approval_authz_code = _build_submit_for_approval_authz_code(
        parent, model, should_filter_by_org, bool(ctx.get('org_relationship_optional')), ctx['item_context_select'],
        _submit_permission_op,
    )
    # x-version-of: at most one open draft per identity, checked in the same
    # transaction as the create (a throw rolls the new row back).
    _version_of = version_of_for(parent, schema) if schema else None
    version_of_create_code = (
        (f"    await assertIdentityActive(tx, created.{_version_of['identity_fk']});\n"
         if _version_of['identity_invalidatable'] else '')
        + f"    await assertSingleOpenDraft(tx, created.{_version_of['identity_fk']}, created.id);\n"
        + f"    // A new row is never numbered: the number is assigned at approval (a form that\n"
        + f"    // submits the field, even empty, must not leave a value behind).\n"
        + f"    await tx.{model}.update({{ where: {{ id: created.id }}, data: {{ {_version_of['number']}: null }} }});"
        if _version_of and can_create else ''
    )
    # x-version-of: the number is system-assigned at approval, so a value a form or
    # an API client sends for it is dropped: create writes null (an empty numeric
    # form field arrives as 0 and would collide on (identity, number) with any other
    # row holding 0), update keeps the stored value.
    version_of_number_param = ''
    if _version_of and re.search(rf"\b{to_camel_case(_version_of['number'])}\??:", parent_params_with_types or ''):
        version_of_number_param = to_camel_case(_version_of['number'])
    version_of_pre_create_code = (
        f"    {version_of_number_param} = null;" if version_of_number_param and can_create else ''
    )
    version_of_pre_update_code = (
        f"    {version_of_number_param} = (_prevRow?.{_version_of['number']} ?? null) as number | null;"
        if version_of_number_param and can_update else ''
    )
    # x-version-of, identity side: an identity with an approved version cannot be
    # deleted (retire it by invalidation instead).
    _version_identity = version_of_identity_for(parent, schema) if schema else None
    version_of_delete_code = (
        f"    await assertIdentityDeletable(tx, _deleteRows.map((r) => r.id));"
        if _version_identity and can_delete else ''
    )
    x_approval_submit_on_field: str | None = None
    # cmd_856 [変更4]: names which model's own service.ts actually exports
    # InsufficientPoolCapacityError, for submit_for_approval.ts.jinja2's
    # import -- `model` itself in the ordinary self-reservation case below,
    # or the reservation-owning PARENT entity in the lines-child case
    # (this entity has no x-reservation of its own; has_reservation stays
    # False for it, so the import can't key off has_reservation here).
    reservation_error_import_model = ''
    # cmd_847: has_reservation AND has_submit_on moves the allocation
    # phase from create-time (tx.model.create(), below) to the submit_on
    # edge -- a draft save must not reserve inventory the entity may never
    # actually submit for. Declaring submit_on with no reservation, or a
    # reservation with no submit_on, both keep today's single call site.
    #
    # cmd_856 [変更3]: this model itself (e.g. purchase_order) may declare
    # no x-approval of its own at all -- the submit_on instead lives on its
    # x-reservation lines entity (e.g. purchase_per_item, resolved into
    # reservation_config['lines_entity'] by build_context.py). When that
    # lines entity has its own submit_on, the parent's create-time
    # reservation_allocation_code (below, gated on `not has_submit_on`)
    # must defer just the same -- a batch of still-draft lines must not get
    # allocated in bulk the instant the parent row is created. Reservation
    # for those lines instead happens per-line, at each line's own
    # submit_for_approval action (change 4).
    has_submit_on = False
    if has_reservation and reservation_config is not None:
        _raw_def_for_submit_on = _raw_def(model, schema) if schema else {}
        _submit_on_field_probe, _ = resolve_approval_submit_on(_raw_def_for_submit_on)
        has_submit_on = _submit_on_field_probe is not None
        if not has_submit_on:
            _lines_entity_for_submit_on = reservation_config.get('lines_entity')
            if _lines_entity_for_submit_on:
                _lines_raw_def_for_submit_on = _raw_def(_lines_entity_for_submit_on, schema) if schema else {}
                _lines_submit_on_field_probe, _ = resolve_approval_submit_on(_lines_raw_def_for_submit_on)
                has_submit_on = _lines_submit_on_field_probe is not None
    if has_approvable_bridge and can_create:
        raw_def_by_model = _raw_def(model, schema) if schema else {}
        x_approval_submit_on_field, x_approval_submit_on_value = resolve_approval_submit_on(raw_def_by_model)
        _reservation_code_for_create = (
            _build_reservation_allocation_code(reservation_config, model, schema, row_var='created')
            if has_reservation and has_submit_on and reservation_config is not None else ''
        )
        approval_edge_trigger_create_code = _build_approval_edge_trigger_create_code(
            approvable_rel, parent, x_approval_submit_on_field, x_approval_submit_on_value,
            reservation_code=_reservation_code_for_create,
        )
        if x_approval_submit_on_field is not None:
            # cmd_834: the previous-row lookup this update trigger needs
            # (_prevRow) is now emitted unconditionally by service.ts.jinja2
            # itself, ahead of validateOnUpdate, for every can_update entity --
            # not only approvable ones (it also feeds validateCustomRules). No
            # separate select-scoped fetch is built here anymore; the trigger
            # code below just reads off that shared full-row fetch.
            #
            # cmd_844: canSubmitForApproval no longer takes a generation-time
            # terminal boolean -- 'terminal_rejected' is now read directly off
            # each round row's own status (see submit_predicate.ts), so
            # x-approval.on_rejected.terminal no longer needs to be threaded
            # through to these two call sites at all.
            if can_update:
                _reservation_code_for_update = (
                    _build_reservation_allocation_code(reservation_config, model, schema, row_var='updated')
                    if has_reservation and has_submit_on and reservation_config is not None else ''
                )
                approval_edge_trigger_update_code = _build_approval_edge_trigger_update_code(
                    approvable_rel, parent, model, x_approval_submit_on_field, x_approval_submit_on_value,
                    reservation_code=_reservation_code_for_update,
                )
            # cmd_841 ruling_4: the explicit submit action exists
            # independent of can_update -- it is precisely the only path
            # for edit: false entities (which have no PUT route at all) to
            # ever reach submit_on's target value.
            _reservation_code_for_submit_action = (
                _build_reservation_allocation_code(reservation_config, model, schema, row_var='row')
                if has_reservation and has_submit_on and reservation_config is not None else ''
            )
            if _reservation_code_for_submit_action:
                reservation_error_import_model = model
            submit_for_approval_action_code = _build_submit_for_approval_action_code(
                approvable_rel['prop_name'], parent, model,
                x_approval_submit_on_field, x_approval_submit_on_value,
                reservation_code=_reservation_code_for_submit_action,
            )
    elif has_approvable_bridge and not can_create:
        # cmd_856 [変更4]: a reservation lines-child (new:false, edit:false
        # -- e.g. purchase_per_item) that owns its own submit_on and
        # approvable bridge, but has neither an add{Parent} nor
        # update{Parent} route of its own -- its only value-mutation path
        # is the PARENT's own nested create/update (changes 1/2/3/5). No
        # create/update edge trigger applies here (there is no
        # add{Parent}/update{Parent} to embed one in); the only route this
        # entity needs is the standalone submit_for_approval action (cmd_841
        # ruling_4), reserving inventory for exactly this one line against
        # the PARENT's reservation config (pool/policy/ledgerDomain) --
        # found via _find_reservation_lines_parent since that config lives
        # on a different entity's raw schema def than this one's own ctx.
        #
        # app-generator#584-related fix: the assumption above ("has
        # neither an add{Parent} nor update{Parent} route") holds only for
        # the reservation lines-child case this branch was written for --
        # it does not hold in general. new:false does not imply edit:false;
        # an entity can have new:false, edit:true (e.g. always created as a
        # side effect of another entity, but still directly PUT-editable
        # thereafter). Such an entity DOES have an update{Parent} route,
        # so the update-time edge trigger must still be built when
        # can_update is true -- mirroring the can_create branch above.
        raw_def_by_model = _raw_def(model, schema) if schema else {}
        x_approval_submit_on_field, x_approval_submit_on_value = resolve_approval_submit_on(raw_def_by_model)
        if can_update and x_approval_submit_on_field is not None:
            _reservation_code_for_update = (
                _build_reservation_allocation_code(reservation_config, model, schema, row_var='updated')
                if has_reservation and has_submit_on and reservation_config is not None else ''
            )
            approval_edge_trigger_update_code = _build_approval_edge_trigger_update_code(
                approvable_rel, parent, model, x_approval_submit_on_field, x_approval_submit_on_value,
                reservation_code=_reservation_code_for_update,
            )
        if x_approval_submit_on_field is not None:
            _reservation_code_for_submit_action = ''
            if schema is not None:
                _lines_parent, _lines_parent_rc = _find_reservation_lines_parent(model, schema)
                if _lines_parent_rc is not None:
                    _child_rc = {
                        **_lines_parent_rc,
                        'lines_entity': '',
                        'lines': None,
                        'hasLines': False,
                        'selfQuantityField': (_lines_parent_rc.get('request') or {}).get('quantityField', 'quantity'),
                    }
                    _reservation_code_for_submit_action = _build_reservation_allocation_code(
                        _child_rc, model, schema, row_var='row',
                    )
                    reservation_error_import_model = _lines_parent
            submit_for_approval_action_code = _build_submit_for_approval_action_code(
                approvable_rel['prop_name'], parent, model,
                x_approval_submit_on_field, x_approval_submit_on_value,
                reservation_code=_reservation_code_for_submit_action,
            )

    has_non_comment_ch = bool(non_comment_ch)

    # Flatten non-m2o rel update params and nested update calls
    flatten_rels_raw = ctx.get('flatten_rels', [])
    non_m2o_flatten  = [r for r in flatten_rels_raw if not r['is_m2o']]

    def _flatten_field_ts_type(f: dict) -> str:
        # Arrays of $ref items (e.g., pre_check_detail.symptoms) carry
        # `is_array: True`. The form ships them as a flat list of label
        # strings (e.g., the symptom `name`), which the service then
        # turns into a Prisma nested create — see below.
        if f.get('is_array'):
            return 'string[]'
        ftype = f['prop_type']
        fmt   = f.get('format')
        null  = f.get('nullable', True)
        sfx   = ' | null' if null else ''
        if ftype == 'string' and fmt in ('date', 'date-time', 'time'):
            return f'Date{sfx}'
        if ftype in ('integer', 'number'):
            return f'number{sfx}'
        if ftype == 'boolean':
            return 'boolean'
        return f'string{sfx}'

    def _resolve_flatten_base_model(target: str) -> str:
        """Return the Prisma model name backing a flatten target.

        Flatten $ref targets are always the bare view entity key, which IS
        the Prisma model name directly — the raw entity's '__' prefix is a
        purely internal JSON-schema bookkeeping artifact that never reaches
        schema.prisma. No stripping needed; this used to strip a literal
        `_detail` suffix pre-Stage4 (e.g. `pre_check_detail` -> `pre_check`)
        when the flatten $ref pointed at the view rather than the base —
        that distinction no longer exists now that the view IS the bare key.
        """
        return target

    flatten_update_params_parts: list[str] = []
    flatten_nested_update_lines: list[str] = []
    flatten_nested_create_lines: list[str] = []

    for _flat in non_m2o_flatten:
        _prop    = _flat['prop_name']
        _target_raw = _flat['target']
        _target  = _resolve_flatten_base_model(_target_raw)
        _rel_name = _flat['relation_name']
        _fields  = [f for f in _flat['fields'] if not f.get('is_fk')]
        if not _fields:
            continue
        # Array-of-$ref fields are transformed into Prisma nested-create
        # shape (`symptoms: { create: [{name}, …] }`) rather than spread
        # raw. Pull them out of the scalar bag and emit explicit relations.
        _array_fields = [f for f in _fields if f.get('is_array')]
        _scalar_fields = [f for f in _fields if not f.get('is_array')]
        _var     = to_camel_case(_prop) + 'UpdateData'
        _ts_type = '{ ' + '; '.join(
            f"{f['name']}: {_flatten_field_ts_type(f)}" for f in _fields
        ) + ' }'
        flatten_update_params_parts.append(f"{_var}: {_ts_type} | null")
        # FK pointing back to parent: {parent_model}_id
        _fk_field = f'{model}_id'
        # Whether the FK back to parent is optional on the target side. When it's
        # optional, "remove" means unlink (set to null and keep the row); when
        # it's required, "remove" means delete. The inline-create path is the
        # same in both cases.
        _target_def = _raw_def(_target, schema) if schema else {}
        _target_props = _target_def.get('properties', {})
        _fk_prop = _target_props.get(_fk_field, {})
        _fk_type = _fk_prop.get('type')
        _parent_fk_optional_on_target = isinstance(_fk_type, list) and 'null' in _fk_type

        # External required FKs that the form does NOT collect — must be
        # derived from the parent's own data (e.g. lifestyle.patient_id is
        # derived from checkup.patient_rel.patient_id). When a derivation path
        # exists, generate the lookup; otherwise fall back to update-only and
        # leave a TODO so the schema author can supply a path.
        _external_req_fks = [
            f for f in _flat['fields']
            if f.get('is_fk') and not f.get('nullable', True) and f.get('fk_target') != parent
        ]

        _derivation_decls: list[str] = []  # `const xId = …` lines
        _create_extras: list[str] = []     # extra `field: xId,` entries spread into create.data
        _derivation_failed = False
        for _fk in _external_req_fks:
            _fk_name = _fk['name']                          # e.g. 'patient_id'
            _fk_target_q = _fk['fk_target']                 # e.g. 'patient'
            _path = find_fk_derivation_path(parent, parent_def, _fk_target_q, schema or {}) if schema else None
            if _path is None:
                _derivation_failed = True
                break
            _local_var = to_camel_case(_target) + to_pascal_case(_fk_name)  # e.g. 'lifestylePatientId'
            if _path['kind'] == 'direct':
                # Parent already has its own FK to this entity — use it.
                _parent_fk_param = to_camel_case(_path['parent_fk'])
                _derivation_decls.append(f"      const {_local_var} = {_parent_fk_param};")
            else:
                # one_hop: query the intermediate table to fetch the FK.
                _parent_fk_param = to_camel_case(_path['parent_fk'])
                _intermediate = _path['intermediate']
                _intermediate_fk = _path['intermediate_fk']
                _row_var = to_camel_case(_target) + to_pascal_case(_intermediate) + 'Row'
                _derivation_decls.append(
                    f"      const {_row_var} = await tx.{_intermediate}.findUnique({{\n"
                    f"        where: {{ id: {_parent_fk_param} }},\n"
                    f"        select: {{ {_intermediate_fk}: true }},\n"
                    f"      }});\n"
                    f"      if (!{_row_var}) throw new Error('{_intermediate} not found while deriving {_target}.{_fk_name}');\n"
                    f"      const {_local_var} = {_row_var}.{_intermediate_fk};"
                )
            _create_extras.append(f"{_fk_name}: {_local_var}, ")

        if _derivation_failed:
            # Schema doesn't expose a path to the external FK — keep the old
            # update-only behaviour so we don't break generation. This branch
            # is hit when the flatten target's required FK target isn't
            # reachable from the parent within two FK hops.
            _create_extras_str = ''
            _has_create_block = False
            flatten_nested_update_lines.append(
                f"    if ({_var}) {{\n"
                f"      await tx.{_target}.updateMany({{\n"
                f"        where: {{ {_fk_field}: id }},\n"
                f"        data: {_var},\n"
                f"      }});\n"
                f"    }} else {{\n"
                f"      // TODO: external required FK on {_target} has no derivable path from {parent}\n"
                f"      await tx.{_target}.updateMany({{\n"
                f"        where: {{ {_fk_field}: id }},\n"
                f"        data: {{ {_fk_field}: null }},\n"
                f"      }});\n"
                f"    }}"
            )
            continue

        _create_extras_str = ''.join(_create_extras)
        # On remove (`null` UpdateData): if the target's parent FK is optional,
        # keep the row and unlink (set FK to null); otherwise delete the row.
        if _parent_fk_optional_on_target:
            _on_null_update = (
                f"      await tx.{_target}.updateMany({{\n"
                f"        where: {{ {_fk_field}: id }},\n"
                f"        data: {{ {_fk_field}: null }},\n"
                f"      }});"
            )
        else:
            _on_null_update = (
                f"      await tx.{_target}.deleteMany({{ where: {{ {_fk_field}: id }} }});"
            )

        # Compose the data object spread into Prisma create/update.
        # If there are array-of-$ref fields (e.g., pre_check.symptoms),
        # they must be peeled off before the spread — Prisma's nested
        # write expects { create: [{name}, …] } shape, not a raw string[]
        # — and re-attached as an explicit relation block. For the update
        # branch of upsert, the array fields can't be set inline; we
        # follow the upsert with a delete-and-recreate step against the
        # item entity.
        if _array_fields:
            _array_destructure_keys = ', '.join(
                f"{f['name']}: {to_camel_case(_prop)}{to_pascal_case(f['name'])}"
                for f in _array_fields
            )
            _scalars_var = f"{to_camel_case(_prop)}Scalars"
            _array_destructure = (
                f"      const {{ {_array_destructure_keys}, ...{_scalars_var} }} = {_var};"
            )
            _array_relation_create_parts: list[str] = []
            for _af in _array_fields:
                _af_name = _af['name']
                _af_var  = f"{to_camel_case(_prop)}{to_pascal_case(_af_name)}"
                _item_target = _af.get('item_target', '')
                _item_props  = _raw_def(_item_target, schema).get('properties', {}) if schema else {}
                _item_label  = 'name' if 'name' in _item_props else 'id'
                _array_relation_create_parts.append(
                    f"...({_af_var}.length > 0 ? {{ {_af_name}: {{ create: {_af_var}.map((v: string) => ({{ {_item_label}: v }})) }} }} : {{}})"
                )
            _array_relation_create_str = ', '.join(_array_relation_create_parts)
            _create_data_body = (
                f"{{ {_fk_field}: created.id, {_create_extras_str}creator_id: actorId, updater_id: actorId, ...{_scalars_var}, {_array_relation_create_str} }}"
            )
            _upsert_create_body = (
                f"{{ {_fk_field}: id, {_create_extras_str}creator_id: actorId, updater_id: actorId, ...{_scalars_var}, {_array_relation_create_str} }}"
            )
            _upsert_update_body = _scalars_var
            # After the upsert, replace the array items (delete-all + create-all).
            _array_post_upsert: list[str] = []
            for _af in _array_fields:
                _af_name = _af['name']
                _af_var  = f"{to_camel_case(_prop)}{to_pascal_case(_af_name)}"
                _item_target = _af.get('item_target', '')
                _item_props  = _raw_def(_item_target, schema).get('properties', {}) if schema else {}
                _item_label  = 'name' if 'name' in _item_props else 'id'
                _row_var = f"{to_camel_case(_target)}Row"
                _array_post_upsert.append(
                    f"      const {_row_var} = await tx.{_target}.findUnique({{ where: {{ {_fk_field}: id }}, select: {{ id: true }} }});\n"
                    f"      if ({_row_var}) {{\n"
                    f"        await tx.{_item_target}.deleteMany({{ where: {{ {_fk_field.replace(model, _target)}: {_row_var}.id }} }});\n"
                    f"        if ({_af_var}.length > 0) {{\n"
                    f"          await tx.{_item_target}.createMany({{ data: {_af_var}.map((v: string) => ({{ {_item_label}: v, {_target}_id: {_row_var}.id }})) }});\n"
                    f"        }}\n"
                    f"      }}"
                )
            _array_post_upsert_str = '\n'.join(_array_post_upsert)
            flatten_nested_update_lines.append(
                f"    if ({_var}) {{\n"
                + (f"{chr(10).join(_derivation_decls)}\n" if _derivation_decls else "")
                + f"{_array_destructure}\n"
                + f"      await tx.{_target}.upsert({{\n"
                f"        where: {{ {_fk_field}: id }},\n"
                f"        create: {_upsert_create_body},\n"
                f"        update: {_upsert_update_body},\n"
                f"      }});\n"
                + f"{_array_post_upsert_str}\n"
                + f"    }} else {{\n"
                f"{_on_null_update}\n"
                f"    }}"
            )
            flatten_nested_create_lines.append(
                f"    if ({_var}) {{\n"
                + (f"{chr(10).join(_derivation_decls)}\n" if _derivation_decls else "")
                + f"{_array_destructure}\n"
                + f"      await tx.{_target}.create({{\n"
                f"        data: {_create_data_body},\n"
                f"      }});\n"
                f"    }}"
            )
        else:
            # No array fields — original spread suffices.
            flatten_nested_update_lines.append(
                f"    if ({_var}) {{\n"
                + (f"{chr(10).join(_derivation_decls)}\n" if _derivation_decls else "")
                + f"      await tx.{_target}.upsert({{\n"
                f"        where: {{ {_fk_field}: id }},\n"
                f"        create: {{ {_fk_field}: id, {_create_extras_str}creator_id: actorId, updater_id: actorId, ...{_var} }},\n"
                f"        update: {_var},\n"
                f"      }});\n"
                f"    }} else {{\n"
                f"{_on_null_update}\n"
                f"    }}"
            )
            flatten_nested_create_lines.append(
                f"    if ({_var}) {{\n"
                + (f"{chr(10).join(_derivation_decls)}\n" if _derivation_decls else "")
                + f"      await tx.{_target}.create({{\n"
                f"        data: {{ {_fk_field}: created.id, {_create_extras_str}creator_id: actorId, updater_id: actorId, ...{_var} }},\n"
                f"      }});\n"
                f"    }}"
            )

    flatten_update_params = ', '.join(flatten_update_params_parts)
    flatten_nested_updates = '\n'.join(flatten_nested_update_lines)
    flatten_nested_creates = '\n'.join(flatten_nested_create_lines)

    # Reservation count mode: build allocation code block
    # cmd_847: skipped here (and built into the submit_on edge trigger
    # instead, above) when has_submit_on -- see that comment for why.
    reservation_allocation_code = ''
    reservation_self_case_notifies = False
    if has_reservation and reservation_config is not None and not has_submit_on:
        reservation_allocation_code = _build_reservation_allocation_code(reservation_config, model, schema)
        # ledger_transaction self-case (no lines_entity) calls
        # notifyApprovalRequestCreated itself (cmd_734) ONLY in the fallback
        # path (no pre-existing approvable_id one-to-one_bridge) — needs the
        # import even though it has no approval_lines_post_create_code. When
        # a bridge exists, the standard afterCreate hook notifies instead
        # (see _reservation_self_case_has_approvable_bridge docstring) and
        # this import would be unused (lint error) if added unconditionally.
        reservation_self_case_notifies = (
            reservation_config.get('transaction_strategy') == 'ledger_transaction'
            and not reservation_config.get('lines_entity')
            and not _reservation_self_case_has_approvable_bridge(reservation_config, model, schema)
        )

    # Reservation item mode (cmd_555): reserve{Entity}() had no caller — wire it into
    # add{Entity}'s own transaction (allocation) and update{Entity}'s own transaction
    # (re-validate the existing allocation against the row's own prior booking excluded).
    item_reservation_create_code = ''
    item_reservation_update_check_code = ''
    if has_item_reservation and reservation_config is not None:
        item_reservation_create_code = _build_item_reservation_create_code(reservation_config, parent_pascal)
        if can_update:
            item_reservation_update_check_code = _build_item_reservation_update_check_code(reservation_config, model)

    # x-approval-lines: pre-create/post-create approval for embedded line
    # children that are new:false (see docs/knowledge/appendix/approval-flow.md §16.10).
    approval_lines_pre_create_code  = ''
    approval_lines_post_create_code = ''
    approval_lines_pre_update_code  = ''
    approval_lines_post_update_code = ''
    if get_approval_lines_props(parent_def, model, schema):
        approval_lines_pre_create_code  = _build_approval_lines_pre_create_code(parent_def, model, schema, mode='create')
        approval_lines_post_create_code = _build_approval_lines_post_create_code(
            parent_def, model, schema,
            reservation_config=(
                reservation_config
                if (has_reservation and has_submit_on and reservation_config is not None)
                else None
            ),
        )
        if can_update:
            approval_lines_pre_update_code  = _build_approval_lines_pre_create_code(parent_def, model, schema, mode='update')
            approval_lines_post_update_code = _build_approval_lines_post_create_code(parent_def, model, schema)

    _insufficient_inventory_error_class_def = (
        "\n\nexport class InsufficientPoolCapacityError extends Error {\n"
        "  constructor(message: string) {\n"
        "    super(message);\n"
        "    this.name = 'InsufficientPoolCapacityError';\n"
        "  }\n"
        "}"
    )
    _reservation_mutation_error_class_def = (
        "\n\nexport class ReservationMutationError extends Error {\n"
        "  constructor(message: string) {\n"
        "    super(message);\n"
        "    this.name = 'ReservationMutationError';\n"
        "  }\n"
        "}"
    )
    if has_reservation:
        insufficient_inventory_error_class = (
            _insufficient_inventory_error_class_def + _reservation_mutation_error_class_def
        )
    elif has_item_reservation:
        insufficient_inventory_error_class = _insufficient_inventory_error_class_def
    else:
        insufficient_inventory_error_class = ''

    reservation_mutation_guard_update = ''
    reservation_mutation_guard_delete = ''
    if has_reservation and reservation_config is not None:
        reservation_mutation_guard_update = _build_reservation_mutation_guard_update(reservation_config, model, schema)
        reservation_mutation_guard_delete = _build_reservation_mutation_guard_delete(reservation_config, model)

    # item mode: assertNoDuplicateReservation added to service_validation import when dateRange present
    _validation_extras = ''
    if has_item_daterange:
        _validation_extras = ', assertNoDuplicateReservation'
    # x-state-machines (Issue #696 Stage 1 PR2b/PR2c correction, cmd_1132c):
    # the gatekeeper check moved to service_validation.ts's own inline
    # convergence-point check (assertTransitionAllowed imported there from
    # lib/state_transitions.ts) -- service.ts itself no longer calls any
    # transition-related function, so it has nothing to import from
    # service_validation.ts for state machines. This used to add a
    # per-field `assertTransitionAllowed{Field}` name (the old dedicated
    # transition{Field}() entry-point design service.ts.jinja2/
    # service_validation.ts.jinja2 themselves already stopped emitting in
    # the same correction) -- left behind here as dead code that broke the
    # TypeScript build for any can_update entity with a governed field
    # (TS2305, no such export), caught empirically because the dogfood
    # schema this generator tests itself against declares no
    # x-state-machines fields (cmd_1121's ruling) so this path was never
    # exercised by `npm run generate-code` against it.
    _pool_entity_pick = (
        f" | '{reservation_config['pool']['entity']}'" if has_item_reservation and reservation_config else ''
    )

    is_payment = bool(ctx.get('is_payment'))
    utility_code = (
        f"import prisma from '@/lib/prisma';\n"
        + (f"import {{ Prisma }} from '@/app/generated/prisma/client';\n" if has_item_reservation or can_create or can_update else '')
        + (
            # normalizeChildRefs is only ever referenced inside
            # snapshot_child_mappings (build_context.py), which is itself
            # embedded in normalizeSnapshot() below -- entirely gated on
            # can_update. Importing it merely because the entity has
            # embedded children (has_non_comment_ch), independent of
            # can_update, left it unused for entities with children that
            # mutate only via a non-update path (e.g. x-splittable's split
            # action) -- same failure shape as the normalizeSnapshot/
            # getCurrentSnapshot fix below (lint finding). Gating on
            # has_non_comment_ch left the same failure shape in a second
            # case (cmd_1047i): has_non_comment_ch reflects the UNNARROWED
            # embedded_ch (kept unchanged for column-hook generation), while
            # snapshot_child_mappings itself is built from write_ch, which
            # PR#530 narrows to exclude a read-only independent grid child
            # (cmd_1047 "Otsu") -- an entity whose embedded children are ALL
            # such read-only children keeps has_non_comment_ch=True while
            # snapshot_child_mappings renders empty, importing an unused
            # normalizeChildRefs. Check the actual rendered string instead.
            f"import {{ {'normalizeValue, ' if can_update else ''}"
            f"{'normalizeChildRefs, ' if (can_update and snapshot_child_mappings) else ''}"
            f"{'assertNotStale, type NormalizedSnapshot' if can_update else ''} }} from '@/lib/normalize';"
            if can_update else ''
        )
        + (
            "\nimport { "
            + ', '.join(filter(None, [
                'validateOnAdd' if can_create else '',
                'validateOnUpdate' if can_update else '',
            ])) + _validation_extras
            + " } from './service_validation';"
            if (can_create or can_update) else ''
        )
        + (f"\nimport {{ assertNoDuplicateReservation }} from './service_validation';" if has_item_daterange and not (can_create or can_update) else '')
        # cmd_923a: post-create side-effect hook, in-tx (see service_after_create.ts).
        # Absolute '@/lib/{model}/...' path, not a relative './...' -- an
        # allOf proxy view (model != parent, e.g. 'setting' -> 'user') has no
        # Prisma model of its own and no service_after_create.ts stub of its
        # own either (write-once guard is model == parent, generate.py); its
        # add{{ parent_pascal }}() must import the model's stub instead, same
        # as service_validation.ts's validateCustomRules import above.
        + (f"\nimport {{ afterCreate }} from '@/lib/{model}/service_after_create';" if can_create else '')
        # x-payment (Issue #775): add{Parent}() opens the Checkout Session.
        + ("\nimport { startPaymentCheckout } from '@/lib/payment/checkout';\nimport { logger } from '@/lib/logger';" if (is_payment and can_create) else '')
        # Idempotency-key support (ai-agent-integration-design.md) -- every
        # create-capable entity's add{{Entity}}() can be called with an
        # idempotency key from the route template; the check/record calls
        # only execute inside the transaction when a caller supplies one.
        + (f"\nimport {{ checkIdempotencyKey, recordIdempotencyKey }} from '@/lib/idempotency';" if can_create else '')
        # cmd_923b: post-update/post-delete/pre-delete hooks, same in-tx
        # convention and absolute-path reasoning as afterCreate above.
        + (f"\nimport {{ afterUpdate }} from '@/lib/{model}/service_after_update';" if can_update else '')
        + (f"\nimport {{ afterDelete }} from '@/lib/{model}/service_after_delete';" if can_delete else '')
        + (f"\nimport {{ validateOnDelete }} from '@/lib/{model}/service_validation_delete';" if can_delete else '')
        + ("\nimport { deleteBridgeAttachments, removeStoredObjects } from '@/lib/attachment/owner_cleanup';"
           if can_delete and ctx.get('bridge_attachment_cleanup') else '')
        # cmd_923b: post-submit side effect hook -- fires once per submit
        # transition (create edge trigger / update edge trigger / the
        # standalone submit_for_approval action all funnel through
        # _build_approval_create_block_for_entity, which emits the call).
        + (f"\nimport {{ afterSubmit }} from '@/lib/{model}/service_after_submit';" if has_approvable_bridge else '')
        + (f"\nimport {{ notify }} from '@/lib/_notifier';"
           if has_assignee_id or child_assignee_notify_create_code or child_assignee_notify_update_code else '')
        + (f"\nimport {{ notifyApprovalRequestCreated }} from '@/lib/_notifyApprovalRequest';"
           f"\nimport {{ resolveApprovableOrganization }} from '@/lib/approval_request/resolve_target';"
           if (approval_lines_post_create_code or approval_lines_post_update_code
               or reservation_self_case_notifies or approval_edge_trigger_create_code
               or approval_edge_trigger_update_code) else '')
        + (f"\nimport {{ canSubmitForApproval }} from '@/lib/approval_request/submit_predicate';"
           if approval_edge_trigger_update_code else '')
        # cmd_844: createId() generates one round_id per submission --
        # needed everywhere _build_approval_create_block_for_entity's output
        # lands (same gating condition as notifyApprovalRequestCreated
        # above, since every one of those call sites embeds that block).
        + (f"\nimport {{ createId }} from '@paralleldrive/cuid2';"
           if (approval_lines_post_create_code or approval_lines_post_update_code
               or reservation_self_case_notifies or approval_edge_trigger_create_code
               or approval_edge_trigger_update_code) else '')
        + (f"\nimport {{ recordAuditEvent }} from '@/lib/audit-log';" if is_audited else '')
        + ("\nimport { invalidatePermissionCache } from '@/lib/authz';" if invalidates_permission_cache else '')
        + ("\nimport { invalidateApiKeyCache } from '@/lib/api-auth';" if invalidates_api_key_cache else '')
        + ("\nimport { pruneStaleApiKeyRoles } from '@/lib/api-key-scope';" if ctx.get('prunes_api_key_roles') and can_update else '')
        + (f"\nimport {{ getAssociatedOrganizations }} from '@/lib/organization/associated_internal';" if org_id_client_writable and (can_create or can_update) else '')
        + ("\nimport { assertFkReferencesUsable } from '@/lib/_fk_reference';" if (fk_write_checks or child_fk_check_create or child_fk_check_update) and (can_create or can_update) else '')
        + ("\nimport { assertStoredFkReferencesReachable } from '@/lib/_fk_reference';" if ctx.get('delete_reference_check') and can_delete else '')
        + (f"\nimport {{ AppError, p2002Field }} from '@/lib/_errors';" if can_create or can_update else '')
        + ("\nimport { p2000Field, p2000Message } from '@/lib/_prisma_value_too_long';" if can_create or can_update else '')
        + (ctx.get('child_exclusive_imports', '') if can_create or can_update else '')
        + (f"\nimport {{ getModelPermissions }} from '@/lib/authz';" if server_value_override_fields and can_create else '')
        + (f"\nimport {{ assertEditAllowed }} from './edit_guard';" if has_edit_guard else '')
        + (f"\nimport {{ assertDeleteAllowed }} from './delete_guard';" if has_delete_guard else '')
        + (("\nimport { assertSingleOpenDraft"
            + (', assertIdentityActive' if _version_of['identity_invalidatable'] else '')
            + " } from './version_of';") if version_of_create_code else '')
        + (f"\nimport {{ assertIdentityDeletable }} from '@/lib/{_version_identity['version']}/version_of';"
           if version_of_delete_code else '')
        + insufficient_inventory_error_class
        # TransactionClient/normalizeSnapshot/getCurrentSnapshot exist solely
        # to support update{{parent}}'s assertNotStale staleness check —
        # defining them unconditionally left all three unused (dangling
        # NormalizedSnapshot import too) when can_update is false, e.g.
        # x-splittable entities that mutate only via their split action
        # (lint finding).
        + (
            f"\n\ntype TransactionClient = Pick<typeof prisma, '{model}'{_pool_entity_pick}>;\n\n"
            f"function normalizeSnapshot(snapshot: Record<string, unknown> | null | undefined): NormalizedSnapshot {{\n"
            f"  const safeSnapshot = (snapshot ?? {{}}) as Record<string, unknown>;\n"
            f"  return {{\n"
            f"    id: String(safeSnapshot.id ?? ''),\n"
            f"{snapshot_field_mappings}"
            + (f"\n{snapshot_child_mappings}" if snapshot_child_mappings else '') +
            f"\n  }};\n}}\n\n"
            f"async function getCurrentSnapshot(tx: TransactionClient, id: string): Promise<NormalizedSnapshot | null> {{\n"
            f"  const current = await tx.{model}.findUnique({{\n"
            f"    where: {{ id }}{snapshot_include_props}\n"
            f"  }});\n\n"
            f"  if (!current) {{\n"
            f"    return null;\n"
            f"  }}\n\n"
            f"  return normalizeSnapshot(current as Record<string, unknown>);\n"
            f"}}"
            if can_update else ''
        )
    )

    return {
        'utility_code':                       utility_code,
        'child_params_for_add':               child_params_for_add,
        'child_params_for_update':            child_params_for_update,
        'flatten_update_params':              flatten_update_params,
        'flatten_nested_updates':             flatten_nested_updates,
        'flatten_nested_creates':             flatten_nested_creates,
        'reservation_allocation_code':        reservation_allocation_code,
        'item_reservation_create_code':       item_reservation_create_code,
        'item_reservation_update_check_code': item_reservation_update_check_code,
        'has_reservation':                    has_reservation,
        'has_item_reservation':               has_item_reservation,
        'reservation_mutation_guard_update':  reservation_mutation_guard_update,
        'reservation_mutation_guard_delete':  reservation_mutation_guard_delete,
        'approval_lines_pre_create_code':     approval_lines_pre_create_code,
        'approval_lines_post_create_code':    approval_lines_post_create_code,
        'approval_lines_pre_update_code':     approval_lines_pre_update_code,
        'approval_lines_post_update_code':    approval_lines_post_update_code,
        'should_filter_by_org':               should_filter_by_org,
        'org_id_client_writable':             org_id_client_writable,
        'fk_write_checks':                   fk_write_checks,
        'child_fk_check_create':             child_fk_check_create,
        'child_fk_check_update':             child_fk_check_update,
        'approval_edge_trigger_create_code':  approval_edge_trigger_create_code,
        'version_of_create_code':             version_of_create_code,
        'version_of_pre_create_code':         version_of_pre_create_code,
        'version_of_pre_update_code':         version_of_pre_update_code,
        'version_of_delete_code':             version_of_delete_code,
        'approval_edge_trigger_update_code':  approval_edge_trigger_update_code,
        'submit_for_approval_action_code':    submit_for_approval_action_code,
        'submit_for_approval_authz_code':     submit_for_approval_authz_code,
        'reservation_error_import_model':     reservation_error_import_model,
        # cmd_923b: exposed so generate.py can gate the service_after_submit.ts
        # write-once stub on the same predicate this function already uses to
        # decide whether the submit edge-trigger/action code exists at all.
        'has_approvable_bridge':              has_approvable_bridge,
    }


# ---------------------------------------------------------------------------
# column_def.tsx
# ---------------------------------------------------------------------------

def column_def_context(ctx: dict, schema: dict) -> dict:
    model            = ctx['model']
    non_comment_ch   = ctx['non_comment_ch']
    parent_rels_raw  = ctx['parent_rels_raw']

    needs_datetime_imports = False
    needs_entity_autocomplete_cell = False
    uses_format_label_value = False
    uses_decimal_format = False
    uses_date_pickers = False
    column_children = []

    for child_raw in non_comment_ch:
        child_name = child_raw['name']
        prop_name  = child_raw['property_name']
        child_def  = _raw_def(child_name, schema)
        child_props = child_def.get('properties', {})

        if not child_props:
            column_children.append({
                'fn_code': (
                    f"export function use{to_pascal_case(prop_name)}Columns(editable: boolean = false): GridColDef[] {{\n"
                    f"  const t = useTranslations('Fields');\n"
                    f"  return [];\n"
                    f"}}"
                )
            })
            continue

        # The parent link is never a grid column: `{model}_id` by convention, plus
        # the column(s) the parent's relation names for a DataGrid child.
        col_skip_keys = {f'{model}_id'}
        if child_raw.get('output_type') not in ('list', 'comments'):
            col_skip_keys |= set(child_raw.get('parent_fk') or ())
        # x-exclusive-parents: the other listed parents' structural FKs are never
        # filled for rows shown under this parent, so they are not grid columns.
        col_skip_keys |= set(child_raw.get('exclusive_parent_fks') or ())

        rel_params = []
        for key, prop in child_props.items():
            if key in col_skip_keys:
                continue
            rel = prop.get('x-relationship', {})
            if rel.get('type') == 'many-to-one':
                param_camel = to_camel_case(key)
                rel_params.append(f"{param_camel}Config?: EntityAutocompleteCellConfig")

        # x-readonly-fields / x-readonly on this child (cmd_874 subtask_874i):
        # already resolved once in build_context.py's _build_child_data (this
        # same child_raw dict — child_raw here IS a children_data entry, see
        # generate.py's `ctx['non_comment_ch']`), so it's read here rather
        # than re-derived from child_def, keeping the fail-closed unknown-
        # property validation in one place.
        readonly_field_names: set = child_raw.get('readonly_field_names') or set()

        # cmd_1047i: embedded DataGrid column ORDER follows the child's own
        # x-display.form declared order when present -- what gets shown (the
        # exclusions below: id/{parent}_id/created_at/updated_at/creator_id,
        # one-to-one_bridge, unrelated *able_id) stays exactly as before.
        # Mirrors build_context.py's export_scalar_fields order source
        # (~L1912: "Order source: x-display.form (if declared) takes the
        # declared order, followed by any remaining scalar properties in
        # schema order") -- ORDER ONLY, appending fields not named in
        # x-display.form after it in their original schema order, rather
        # than the form-view/CSV-export pattern (`_ordered_fields = [f for f
        # in _x_display_form if f in jsx_by_field]`), which also narrows the
        # rendered SET to x-display.form's membership -- that set-narrowing
        # is deliberate there (x-display.form is documented as "also the set
        # of fields this view renders" for those renderers), but pulling
        # that same behavior into this DataGrid column loop would silently
        # drop a currently-shown column absent from x-display.form. Nothing
        # here re-derives the shown set from x-display.form at all.
        _child_x_display_form = (child_def.get('x-display') or {}).get('form')
        if _child_x_display_form:
            # x-display.form may name a field this child has no property for
            # at all (e.g. parent-level info) -- filter to child_props FIRST
            # so the loop below never does a bare child_props[key] lookup on
            # a name that was never a column here (point (2) from the ruling:
            # such a name must never newly appear as a shown column either).
            _column_order_source = [k for k in _child_x_display_form if k in child_props] + [
                k for k in child_props if k not in _child_x_display_form
            ]
        else:
            _column_order_source = list(child_props.keys())

        columns = []
        col_ns_hooks: list[str] = []
        col_seen_ns: set[str] = set()
        for key in _column_order_source:
            prop = child_props[key]
            if key in ('id', 'created_at', 'updated_at', 'creator_id') or key in col_skip_keys:
                continue

            col_editable = 'false' if key in readonly_field_names else 'editable'

            rel = prop.get('x-relationship', {})
            # Internal bridge FKs are implementation details, never shown as a
            # plain column: one-to-one_bridge relations (e.g. approvable_id)
            # and unrelated *able_id technical FKs (e.g.
            # inventory_transactionable_id) — mirrors the form-body exclusion
            # in build_context.py's _child_bridge_excludes.
            if rel.get('type') == 'one-to-one_bridge':
                continue
            if not rel and key.endswith('able_id'):
                continue
            if rel.get('type') == 'many-to-one':
                needs_entity_autocomplete_cell = True
                label_base   = key.removesuffix('_id')
                header_camel = to_camel_case(label_base)
                prop_camel   = to_camel_case(key)
                param_name   = f'{prop_camel}Config'
                label_field  = rel.get('labelField', 'name')
                # label_field may be a single field name or a composite path list
                # (e.g. ['product.name', 'location', 'lot_number']) — always go
                # through build_label_expression rather than raw `row.{label_base}.
                # {label_field}` property access, which breaks on composite/array
                # labelField.
                label_built = build_label_expression(f'row.{label_base}', label_field, rel.get('target'), schema)
                if label_built['has_format']:
                    uses_format_label_value = True
                # When the config is provided, pick uses EntityAutocomplete (any object selectable
                # via server-side search). When it's missing, the column is read-only with the
                # included relation's label.
                columns.append(
                    f"    ...({param_name}\n"
                    f"      ? [{{ field: '{key}', headerName: t('{header_camel}'), width: 200, editable: {col_editable},\n"
                    f"          renderEditCell: (params: GridRenderEditCellParams) => (\n"
                    f"            <EntityAutocompleteCellEditor {{...params}} config={{{param_name}}} />\n"
                    f"          ),\n"
                    f"          valueFormatter: entityAutocompleteValueFormatter({param_name}) }}]\n"
                    f"      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                    f"      : [{{ field: '{key}', headerName: t('{header_camel}'), width: 200, editable: false, valueGetter: (_value: any, row: any) => {label_built['expression']} }}]),"
                )
                continue

            header_camel = to_camel_case(key)
            actual = _get_actual_type(prop)
            fmt    = prop.get('format')
            width  = 150

            if key == 'order':
                columns.append(f"    {{ field: '{key}', headerName: t('{key}'), width: 50, editable: false, type: 'number' }},")
                continue

            prop_type_raw = prop.get('type')
            is_bool = (prop_type_raw == 'boolean' or (isinstance(prop_type_raw, list) and 'boolean' in prop_type_raw))
            is_int  = (prop_type_raw == 'integer' or (isinstance(prop_type_raw, list) and 'integer' in prop_type_raw))
            enum_vals = prop.get('enum')

            if prop.get('_prisma_json_type'):
                # Prisma Json column (Issue #907): shown as JSON text and never
                # edited in a cell -- a cell editor would write a string into it.
                # An editable Json field needs an x-custom-component.
                columns.append(
                    f"    {{ field: '{key}', headerName: t('{header_camel}'), width: {width}, editable: false,\n"
                    f"      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                    f"      valueFormatter: (value: any) => (value == null ? '' : JSON.stringify(value)) }},"
                )
                continue

            if is_bool:
                columns.append(f"    {{ field: '{key}', headerName: t('{header_camel}'), width: 100, editable: {col_editable}, type: 'boolean' }},")
            elif is_int and isinstance(enum_vals, list):
                is_nullable = isinstance(prop_type_raw, list) and 'null' in prop_type_raw
                opts = ', '.join(_int_enum_option(v, i) for i, v in enumerate(enum_vals))
                null_opt = "{ value: '' as const, label: '-- None --' }"
                value_opts = f'{null_opt}, {opts}' if is_nullable else opts
                extra = ''
                if is_nullable:
                    extra = (
                        f",\n      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                        f"      valueGetter: (value: any) => value ?? '',\n"
                        f"      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                        f"      valueSetter: (value: any, row: any) => ({{ ...row, {key}: value === '' ? null : value }})"
                    )
                columns.append(f"    {{ field: '{key}', headerName: t('{header_camel}'), width: 150, editable: {col_editable}, type: 'singleSelect' as const, valueOptions: [{value_opts}]{extra} }},")
            elif is_int:
                columns.append(f"    {{ field: '{key}', headerName: t('{header_camel}'), width: 100, editable: {col_editable}, type: 'number' }},")
            elif actual == 'string' and fmt in ('date', 'date-time', 'time'):
                # issue #540: valueFormatter must follow the field's own
                # `format` (date/date-time/time) instead of a fixed
                # 'YYYY-MM-DD HH:mm' -- reuse the shared formatLabelValue()
                # helper (lib/_format.ts) already used by the independent
                # list page's DataGridClient, rather than a second
                # hand-rolled dayjs format string here. MUI's built-in
                # column `type` is aligned too: 'date' gets its own type so
                # the built-in filter UI offers a date (not date-time)
                # range; 'time' has no dedicated MUI GridColDef type, so it
                # keeps 'dateTime' (unchanged from before this fix).
                uses_format_label_value = True
                uses_date_pickers = True
                mui_col_type = 'date' if fmt == 'date' else 'dateTime'
                columns.append(
                    f"    {{\n"
                    f"      field: '{key}',\n"
                    f"      headerName: t('{header_camel}'),\n"
                    f"      width: 250,\n"
                    f"      editable: {col_editable},\n"
                    f"      type: '{mui_col_type}',\n"
                    f"      ...dateColumnProps('{mui_col_type}'),\n"
                    f"      valueFormatter: (value) => formatLabelValue(value, '{fmt}'),\n"
                    f"    }},"
                )
            elif actual == 'string' and isinstance(enum_vals, list) and _native_enum_ns(prop):
                native_ns = _native_enum_ns(prop)
                is_nullable = isinstance(prop_type_raw, list) and 'null' in prop_type_raw
                if native_ns not in col_seen_ns:
                    col_seen_ns.add(native_ns)
                    col_ns_hooks.append(f"  const t{native_ns} = useTranslations('{native_ns}');")
                opts = ', '.join(
                    f"{{ value: '{v}', label: t{native_ns}('{_native_enum_key(v)}') }}"
                    for v in enum_vals
                )
                null_opt = "{ value: '' as const, label: '-- None --' }"
                value_opts = f'{null_opt}, {opts}' if is_nullable else opts
                extra = ''
                if is_nullable:
                    extra = (
                        f",\n      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                        f"      valueGetter: (value: any) => value ?? '',\n"
                        f"      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                        f"      valueSetter: (value: any, row: any) => ({{ ...row, {key}: value === '' ? null : value }})"
                    )
                columns.append(f"    {{ field: '{key}', headerName: t('{header_camel}'), width: 150, editable: {col_editable}, type: 'singleSelect' as const, valueOptions: [{value_opts}]{extra} }},")
            elif actual == 'string' and prop.get('x-decimal-scale') is not None:
                uses_decimal_format = True
                _scale = int(prop['x-decimal-scale'])
                columns.append(
                    f"    {{ field: '{key}', headerName: t('{header_camel}'), width: {width}, editable: {col_editable},\n"
                    f"      // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                    f"      valueFormatter: (value: any) => formatDecimalDisplay(value, {_scale}) }},"
                )
            else:
                columns.append(f"    {{ field: '{key}', headerName: t('{header_camel}'), width: {width}, editable: {col_editable} }},")

        rel_params_str = (', ' + ', '.join(rel_params)) if rel_params else ''
        _col_ns_hooks_str = ('\n' + '\n'.join(col_ns_hooks)) if col_ns_hooks else ''
        fn_code = (
            f"export function use{to_pascal_case(prop_name)}Columns(editable: boolean = false{rel_params_str}): GridColDef[] {{\n"
            f"  const t = useTranslations('Fields');{_col_ns_hooks_str}\n"
            f"  return [\n"
            + '\n'.join(columns) +
            f"\n  ];\n"
            f"}}"
        )
        column_children.append({'fn_code': fn_code})

    return {
        'column_children': column_children,
        'needs_datetime_imports': needs_datetime_imports,
        'needs_entity_autocomplete_cell': needs_entity_autocomplete_cell,
        'uses_format_label_value': uses_format_label_value,
        'uses_decimal_format': uses_decimal_format,
        'uses_date_pickers': uses_date_pickers,
    }


# ---------------------------------------------------------------------------
# form_view.tsx
# ---------------------------------------------------------------------------

def child_grid_props_with_custom_view(children: list[dict]) -> set[str]:
    """Property names of the grid children whose array property declares
    `x-custom-component` with a `view` target: the parent's view page draws the
    hand-written components/{entity}/{prop}_view.tsx in place of the read-only grid
    (Issue #1465). Applies to an embedded one-to-many child and to an x-bridge child
    (the key sits on the bridge's array property). Independent of the `upsert` target."""
    return {
        c['property_name'] for c in children
        if c.get('output_type') not in ('list', 'comments')
        and (c.get('relationship') or {}).get('type') != 'many-to-many'
        and isinstance(c.get('custom_component'), dict)
        and 'view' in (c['custom_component'].get('target') or [])
    }


def form_view_context(ctx: dict, schema: dict | None = None) -> dict:
    parent        = ctx['parent']
    model         = ctx['model']
    parent_pascal = ctx['parent_pascal']
    parent_camel  = ctx['parent_camel']
    filtered_props = ctx['filtered_props']
    model_def     = ctx['model_def']
    parent_rels   = ctx['parent_rels']
    children_raw  = ctx['children_raw']
    use_dayjs     = False
    # x-display.form (if declared) is also the set of fields this view
    # actually renders -- a field present in filtered_props but absent from
    # it never reaches _ordered_fields below. Computed up front (not just at
    # the ordering step) so the per-field loops can skip building
    # display-only side effects (option arrays, import-trigger flags) for a
    # field that will never be emitted -- see cmd_1007 (22 unused-var lint
    # warnings traced to this asymmetry: these loops used to run
    # unconditionally for every field in filtered_props regardless of
    # whether x-display.form would later drop it from the rendered output).
    _x_display_form = (model_def.get('x-display') or {}).get('form')
    _x_display_form_set = set(_x_display_form) if _x_display_form else None
    def _displayed(p: str) -> bool:
        return _x_display_form_set is None or p in _x_display_form_set
    # Set when any read-only TextField value uses formatLabelValue — the
    # generated FormView must then import it.
    uses_format_label_value = False
    # Set when any read-only TextField value uses formatDecimalDisplay — the
    # generated FormView must then import it.
    uses_decimal_format = False

    rel_by_prop = {r['prop_name']: r for r in ctx['parent_rels_raw']}
    # Add selector OTO rels to rel_by_prop so they display like many-to-one (label + view link)
    for _oto_r in ctx.get('selector_oto_rels', []):
        rel_by_prop[_oto_r['prop_name']] = {
            'prop_name': _oto_r['prop_name'],
            'label_field': _oto_r['label_field'],
            'label_field_is_date': _oto_r.get('label_field_is_date', False),
            'relation_name': _oto_r['relation_name'],
            'target': _oto_r['target'],
            'is_selector_oto': True,  # FK prop not in src type; use relation?.id for linking
        }
    one_to_one_fk_props = {r['prop_name'] for r in ctx.get('one_to_one_rels', [])}
    flatten_rels_raw = ctx.get('flatten_rels', [])
    flatten_m2o_fk_props = ctx.get('flatten_m2o_fk_props', set())
    # Direct-attachment FK rels (cmd_788): rendered via SingleAttachmentDisplay
    # below, never as a plain FK TextField or an EntityAutocomplete -- see
    # get_direct_attachment_fk_props()'s docstring for why they are kept out
    # of rel_by_prop/parent_rels entirely.
    direct_attachment_rels = ctx.get('direct_attachment_rels', [])
    direct_attachment_by_prop = {r['prop_name']: r for r in direct_attachment_rels}
    # Unrelated *able_id technical FKs with no x-relationship (e.g.
    # inventory_transactionable_id) are system-managed internal bridge FKs —
    # mirrors the same exclusion in column_def_context.
    bridge_fk_no_rel_props = {
        k for k in filtered_props
        if k.endswith('able_id') and not filtered_props[k].get('x-relationship')
    }
    # m2o flatten FK props are rendered as accordion sections, not plain FK TextFields.
    # Direct-attachment FK props (x-relationship type:direct) stay IN parent_props
    # (unlike one_to_one_fk_props/flatten_m2o_fk_props) so they take part in the
    # normal x-display.form / schema-order placement below -- the classification
    # loop diverts them to SingleAttachmentDisplay before any generic branch.
    EXCLUDE = (
        {'id', 'created_at', 'updated_at', 'creator_id'}
        | one_to_one_fk_props | flatten_m2o_fk_props | bridge_fk_no_rel_props
    )
    parent_props = [k for k in filtered_props if k not in EXCLUDE]

    custom_view_props = [
        p for p in parent_props
        if (isinstance((filtered_props[p].get('x-custom-component') or {}), dict) and
            'view' in ((filtered_props[p].get('x-custom-component') or {}).get('target') or []))
    ]

    # write_only_props (cmd_801, widened in subtask_810e): credential-material
    # fields declared upsert-only (e.g. password, api_key — see
    # is_write_only_prop()). Never rendered on the view page at all -- not
    # even as a generic read-only text field -- so no path here falls
    # through to `other_flds` and echoes the raw stored secret.
    # get{{Parent}}Detail() (getters.ts.jinja2) strips these same fields from
    # `src` before this component ever receives them, so this is
    # belt-and-suspenders against a future field that reaches FormView some
    # other way.
    #
    # Computed from model_def's full properties (not filtered_props): an
    # entity whose x-generate.fields allowlist omits a write-only field
    # (e.g. this repo's own `user` entity — fields: [name, image_id, roles],
    # password/api_key excluded) would otherwise make this set empty here,
    # which is harmless for FormView (the field was never going to render
    # anyway) but was the same root cause that let getters.ts's read-path
    # spread leak the raw column when write_only_field_names was computed
    # the same filtered_props-based way (see build_context.py's
    # write_only_field_names, the actual leak site fixed alongside this).
    write_only_props = set(get_write_only_field_names(model_def.get('properties', {})))

    date_time_flds     = []
    image_flds         = []
    link_uri_flds      = []
    file_uri_flds      = []
    boolean_flds       = []
    enum_integer_flds  = []
    enum_native_flds   = []
    other_flds         = []

    direct_attachment_flds = []
    for p in parent_props:
        if p in custom_view_props:
            continue
        if p in write_only_props:
            continue
        if p in direct_attachment_by_prop:
            direct_attachment_flds.append(p)
            continue
        prop   = filtered_props[p]
        actual = _get_actual_type(prop)
        fmt    = prop.get('format')
        if actual == 'string' and fmt in ('date', 'date-time', 'time'):
            date_time_flds.append(p)
        elif actual == 'string' and fmt == 'uri':
            _kind = get_uri_kind(prop)
            if _kind == 'link':
                link_uri_flds.append(p)
            elif _kind == 'file':
                file_uri_flds.append(p)
            else:
                image_flds.append(p)
        elif actual == 'boolean':
            boolean_flds.append(p)
        elif actual in ('integer', 'number') and isinstance(prop.get('enum'), list):
            enum_integer_flds.append(p)
        elif _native_enum_ns(prop) and isinstance(prop.get('enum'), list):
            enum_native_flds.append(p)
        else:
            other_flds.append(p)

    # Scoped to *displayed* date fields only (cmd_1007) -- date_time_flds is
    # populated before x-display.form filtering, so an entity whose only
    # date field(s) are excluded from x-display.form would otherwise still
    # unconditionally import DateTimeWrapper despite never rendering it (the
    # `needs_datetime_wrapper = True` a few lines below, inside the flatten
    # loop, is a separate and unrelated trigger -- flatten accordion fields
    # aren't gated by x-display.form, so that one stays unconditional).
    needs_datetime_wrapper = any(_displayed(p) for p in date_time_flds)
    needs_image_display    = bool(image_flds)
    needs_link_display     = bool(link_uri_flds)
    needs_single_attachment_display = bool(file_uri_flds) or bool(direct_attachment_rels)

    def _tf(p: str):
        return to_camel_case(p)

    # jsx_by_field: every rendered field's JSX keyed by field name, regardless
    # of type bucket. Final assembly order comes from x-display.form (if
    # declared) or plain schema declaration order (parent_props) — see the
    # `all_parent_fields` assembly below. The per-type loops below only
    # decide HOW to render a field, never WHERE it lands.
    jsx_by_field: dict[str, str] = {}

    # Text fields (incl. relationship display)
    entity_select_props_view = {
        p for p in other_flds
        if filtered_props.get(p, {}).get('x-entity-select')
    }
    entity_select_options = ctx.get('entity_select_options', [])
    enum_ns_hooks  = []
    enum_opt_setups = []
    seen_ns = set()
    for p in other_flds:
        fk = _tf(p)
        if p in entity_select_props_view:
            opts_var = f'{safe_var_name(p)}Options'
            opts_items = ', '.join(
                f"{{ value: '{o['value']}', label: te('{o['key']}') }}"
                for o in entity_select_options
            )
            jsx_by_field[p] = (
                f"      <AppFieldText\n        label={{tf('{fk}')}}\n"
                f"        value={{[{opts_items}].find((o) => o.value === src.{p})?.label ?? src.{p} ?? ''}}\n"
                f"        readOnly\n      />"
            )
        else:
            # Option arrays / import-trigger flags / the useTranslations ns
            # dedup set are only meaningful for a field that will actually
            # be emitted below (_ordered_fields) -- x-display.form can
            # exclude p from that even though it's still classified here
            # (cmd_1007). An undisplayed field gets its own throwaway
            # seen_ns so it can never consume the dedup slot a later
            # *displayed* field sharing the same enum namespace still needs.
            built = _readonly_display_field(
                p, filtered_props, rel_by_prop, schema,
                seen_ns if _displayed(p) else set(),
            )
            jsx_by_field[p] = built['jsx']
            if _displayed(p):
                if built['uses_format_label_value']:
                    uses_format_label_value = True
                if built['uses_decimal_format']:
                    uses_decimal_format = True
                enum_ns_hooks.extend(built['ns_hooks'])
                enum_opt_setups.extend(built['opt_setups'])

    # DateTime / Image / Boolean / Enum fields — same shared renderer as
    # above, dispatching by actual type (see `_readonly_display_field`).
    for p in date_time_flds + image_flds + boolean_flds + enum_integer_flds + enum_native_flds:
        built = _readonly_display_field(
            p, filtered_props, rel_by_prop, schema,
            seen_ns if _displayed(p) else set(),
        )
        jsx_by_field[p] = built['jsx']
        if _displayed(p):
            if built['use_dayjs']:
                use_dayjs = True
            if built['uses_decimal_format']:
                uses_decimal_format = True
            enum_ns_hooks.extend(built['ns_hooks'])
            enum_opt_setups.extend(built['opt_setups'])

    # x-uri-kind: link fields — a plain external link, not an image (the
    # template already carries a `needs_link_display`-gated
    # AppFieldExternalLink import; this is what actually populates it).
    for p in link_uri_flds:
        fk = _tf(p)
        jsx_by_field[p] = f"      <AppFieldExternalLink label={{tf('{fk}')}} href={{src.{p}}} />"

    # x-uri-kind: file fields (cmd_776(3)) — a plain uploaded file (not an
    # image): SingleAttachmentDisplay renders a download link, not an <img>.
    for p in file_uri_flds:
        fk = _tf(p)
        jsx_by_field[p] = (
            f"      <SingleAttachmentDisplay url={{src.{p}}} kind=\"file\" alt={{tf('{fk}')}} />"
        )

    # Direct-attachment FK fields (cmd_788): x-relationship type:direct.
    # src.{relation_name} is the included attachment row (name/path/type,
    # already decrypted/stripped by get{{ parent_pascal }}Detail — see
    # getters.ts.jinja2), never the raw {{prop_name}} FK id.
    for p in direct_attachment_flds:
        rel_name = direct_attachment_by_prop[p]['relation_name']
        fk = _tf(rel_name)
        jsx_by_field[p] = (
            f"      <SingleAttachmentDisplay\n"
            f"        url={{src.{rel_name}?.path ?? null}}\n"
            f"        name={{src.{rel_name}?.name ?? null}}\n"
            f"        kind={{src.{rel_name}?.type ?? 'file'}}\n"
            f"        alt={{tf('{fk}')}}\n"
            f"      />"
        )

    # Custom view fields
    for p in custom_view_props:
        jsx_by_field[p] = f"      <{to_pascal_case(p)} value={{src.{safe_var_name(p)}}} />"
    custom_view_imports = '\n'.join(
        f"import {to_pascal_case(p)} from './{p}';" for p in custom_view_props
    )
    # Grid children drawn on this page by a hand-written view component (Issue #1465).
    custom_view_grid_props = child_grid_props_with_custom_view(children_raw)
    _custom_view_grid_imports = [
        f"import {to_pascal_case(p)}View from './{p}_view';" for p in sorted(custom_view_grid_props)
    ]
    if _custom_view_grid_imports:
        custom_view_imports = '\n'.join(filter(None, [custom_view_imports, *_custom_view_grid_imports]))

    # Display order: x-display.form (if declared) takes the declared order;
    # otherwise plain schema declaration order (parent_props already carries
    # that order — filter_fields()/parent_props preserve dict insertion
    # order). Either way, the type-bucket concatenation that used to
    # override this (text -> enum_int -> enum_native -> bool -> dt -> img ->
    # custom) is gone — the writer's declared order is authoritative.
    # (_x_display_form itself is computed at the top of this function.)
    if _x_display_form:
        _ordered_fields = [f for f in _x_display_form if f in jsx_by_field]
    else:
        _ordered_fields = [f for f in parent_props if f in jsx_by_field]
    # x-ui.width: same AppFormFieldWrapper sizing FormUpsert applies, so a
    # field keeps its width between the view and the new/edit pages. Applied
    # to every rendered field (whatever its type) that declares it.
    has_box_import = False
    _sized_jsx: dict[str, str] = {}
    for f in _ordered_fields:
        _cols = _ui_width_cols(filtered_props.get(f, {}))
        if _cols:
            has_box_import = True
        _sized_jsx[f] = _maybe_box_wrap(jsx_by_field[f], _cols)
    all_parent_fields = '\n'.join(_sized_jsx[f] for f in _ordered_fields)

    # Reverse OTO rels (FK in target): display as labeled fields with view links
    reverse_oto_rels = ctx.get('reverse_oto_rels', [])
    reverse_oto_jsxs = []
    for r in reverse_oto_rels:
        prop       = r['prop_name']
        target     = r['target']
        label_f    = r['label_field']
        label_fk   = to_camel_case(prop)
        target_pascal = to_pascal_case(target)
        value_expr = f"src.{prop}?.{label_f}?.toString() || ''"
        fk_id_expr = f"src.{prop}?.id"
        reverse_oto_jsxs.append(
            f"      <AppFieldRelation\n"
            f"        label={{tf('{label_fk}')}}\n"
            f"        value={{{value_expr}}}\n"
            f"        href={{{fk_id_expr} ? `/{target}/view/${{{fk_id_expr}}}` : null}}\n"
            f"        readOnly\n"
            f"      />"
        )
    reverse_oto_fields = '\n'.join(reverse_oto_jsxs)

    # Flatten accordion sections
    flatten_enum_opt_setups: list[str] = []
    flatten_sections_list: list[str] = []
    has_accordion_rel_links = False
    has_flatten_array = False

    for _fr in flatten_rels_raw:
        _prop = _fr['prop_name']
        _prop_camel = to_camel_case(_prop)
        _inner: list[str] = []

        for _field in _fr['fields']:
            _fname = _field['name']
            _fcamel = to_camel_case(_fname)

            if _field.get('is_array'):
                # Render the array as a read-only ListWrapper, matching how
                # the standalone _detail page of the target entity shows
                # its own children. The data path is `src.{prop}.{field}`
                # (e.g., `src.pre_check.symptoms`) — the parent's getter
                # already fetches it through the *_detail $ref include
                # chain. `as any` cast: the parent's static type may not
                # carry the nested array shape (it's typed as the bare
                # target's properties, not the _detail's extension).
                _item_target = _field.get('item_target', '')
                _item_props  = _raw_def(_item_target, schema).get('properties', {})
                _item_label  = 'name' if 'name' in _item_props else 'id'
                has_flatten_array = True
                _inner.append(
                    f"        <div>\n"
                    f"          {{/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}}\n"
                    f"          <ListWrapper\n"
                    f"            items={{((src.{_prop} as any)?.{_fname} ?? []).map((f: any) => ({{\n"
                    f"              id: f.id,\n"
                    f"              value: (f.{_item_label} ?? ''),\n"
                    f"              label: (f.{_item_label} ?? ''),\n"
                    + record_href_line(_item_target, schema, 'f', '              ')
                    + f"            }}))}}\n"
                    f"            itemType=\"text\"\n"
                    f"            showTitle={{true}}\n"
                    f"            title={{tf('{_fcamel}')}}\n"
                    f"          />\n"
                    f"        </div>"
                )
                continue

            if _field.get('is_fk'):
                has_accordion_rel_links = True
                _rel_name = _field['relation_name']
                _rel_camel = to_camel_case(_rel_name)
                _fk_target = _field['fk_target']
                _fk_target_pascal = to_pascal_case(_fk_target)
                _fk_label = _field['fk_label_field']
                # Use 'as any' to bypass TypeScript since the nested FK may not be in the base type
                _id_expr = f"(src.{_prop} as any)?.{_rel_name}?.id"
                _val_expr = f"(src.{_prop} as any)?.{_rel_name}?.{_fk_label}?.toString() || ''"
                _inner.append(
                    f"        {{/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}}\n"
                    f"        <AppFieldRelation\n"
                    f"          label={{tf('{_rel_camel}')}}\n"
                    f"          value={{{_val_expr}}}\n"
                    f"          href={{{_id_expr} ? `/{_fk_target}/view/${{{_id_expr}}}` : null}}\n"
                    f"          readOnly\n"
                    f"        />"
                )
            elif _field.get('format') in ('date', 'date-time', 'time'):
                _fmt = _field.get('format')
                needs_datetime_wrapper = True
                _show_time = '' if _fmt in ('date-time', 'time') else ' show_time={false}'
                _show_date = ' show_date={false}' if _fmt == 'time' else ''
                if _fmt == 'date':
                    use_dayjs = True
                    _date_expr = f"{{src.{_prop}?.{_fname} ? dayjs(new Date(src.{_prop}?.{_fname}).toISOString().slice(0, 10) + 'T00:00:00').toDate() : null}}"
                else:
                    _date_expr = f"{{src.{_prop}?.{_fname} ?? null}}"
                _inner.append(
                    f"        <DateTimeWrapper label={{tf('{_fcamel}')}} date_time={_date_expr}{_show_time}{_show_date} readOnly />"
                )
            elif _field.get('prop_type') == 'boolean':
                _inner.append(
                    f"        <AppFieldBoolean\n"
                    f"          label={{tf('{_fcamel}')}}\n"
                    f"          checked={{Boolean(src.{_prop}?.{_fname})}}\n"
                    f"          readOnly\n"
                    f"        />"
                )
            elif _field.get('prop_type') in ('integer', 'number') and _field.get('enum'):
                _enum_vals = _field['enum']
                _opts = ', '.join(_int_enum_option(v, i) for i, v in enumerate(_enum_vals))
                _state = safe_var_name(f'{_prop}_{_fname}')
                flatten_enum_opt_setups.append(f"  const {_state}Options = [{_opts}];")
                _inner.append(
                    f"        <AppFieldText\n          label={{tf('{_fcamel}')}}\n"
                    f"          value={{{_state}Options.find(o => o.value === src.{_prop}?.{_fname})?.label ?? ''}}\n"
                    f"          readOnly\n        />"
                )
            else:
                # x-ui.rows on the flattened target's own column: multi-line
                # here too, mirroring the FormUpsert accordion text input.
                _flat_rows = None
                if _field.get('prop_type') == 'string':
                    _flat_target_props = _raw_def(_fr.get('target', ''), schema).get('properties', {}) if schema else {}
                    _flat_rows = _ui_text_rows(_fname, _flat_target_props.get(_fname, {}))
                _flat_rows_attrs = f"          multiline\n          rows={{{_flat_rows}}}\n" if _flat_rows else ''
                _inner.append(
                    f"        <AppFieldText\n          label={{tf('{_fcamel}')}}\n"
                    f"          value={{src.{_prop}?.{_fname}?.toString() ?? ''}}\n"
                    f"{_flat_rows_attrs}"
                    f"          readOnly\n        />"
                )

        flatten_sections_list.append(
            f"      <AppSection label={{te('{_prop_camel}')}}>\n"
            + ('\n'.join(_inner) + '\n' if _inner else '')
            + "      </AppSection>"
        )

    needs_accordion = bool(flatten_rels_raw)
    flatten_sections = '\n'.join(flatten_sections_list)

    # Children view grids
    has_commentable      = ctx.get('has_commentable', False)
    commentable_rel_name = ctx.get('commentable_rel_name', 'commentable')
    has_comment_children = has_commentable or any(c.get('output_type') == 'comments' for c in children_raw)
    has_list_children    = any(c.get('output_type') == 'list' for c in children_raw)
    grid_children        = [c for c in children_raw if c.get('output_type') not in ('list', 'comments')]
    col_fn_names         = [f"use{to_pascal_case(c['property_name'])}Columns" for c in grid_children]

    # cmd_522c: comment display uses <MentionText> instead of plain text when
    # the shared comment entity has an x-mention field. Wired via
    # CommentListWrapper's renderMessage render-prop (never a direct import
    # inside that always-present static component — see its own docstring).
    comment_has_mention = ctx.get('comment_has_mention', False)
    _render_message_prop = (
        "        renderMessage={(c) => <MentionText text={c.message} userContext={mentionUserContext ?? {}} canViewUserProfile={Boolean(canViewUserProfile)} />}"
        if comment_has_mention else ""
    )

    child_view_grids = []
    # Bridge-based comment section (commentable one-to-one)
    if has_commentable:
        child_view_grids.append(
            f"      <CommentListWrapper\n"
            f"        comments={{src.{commentable_rel_name}?.comments ?? []}}\n"
            f"        showTitle={{true}}\n"
            f"        title={{tf('comments')}}\n"
            f"        permissions={{{{ create: false, delete: false }}}}\n"
            + (f"{_render_message_prop}\n" if _render_message_prop else "")
            + f"      />"
        )
    for child in children_raw:
        prop = child['property_name']
        child_camel = to_camel_case(prop)
        ot = child.get('output_type')
        if ot == 'comments':
            child_view_grids.append(
                f"      <CommentListWrapper\n"
                f"        comments={{src.{prop}}}\n"
                f"        showTitle={{true}}\n"
                f"        title={{tf('{child_camel}')}}\n"
                f"        permissions={{{{ create: false, delete: false }}}}\n"
                + (f"{_render_message_prop}\n" if _render_message_prop else "")
                + f"      />"
            )
        elif ot == 'list':
            ft = child.get('file_type')
            if ft:
                child_view_grids.append(
                    f"      <div>\n"
                    f"        <ListWrapper\n"
                    f"          items={{src.{prop}.map(f => ({{\n"
                    f"            id: f.id,\n"
                    f"            value: f.path,\n"
                    f"            label: f.name,\n"
                    f"          }}))}}\n"
                    f"          itemType=\"file\"\n"
                    f"          fileVariant=\"{ft}\"\n"
                    f"          showTitle={{true}}\n"
                    f"          title={{tf('{child_camel}')}}\n"
                    f"        />\n"
                    f"      </div>"
                )
            else:
                _rel = child.get('relationship') or {}
                _lf = _rel.get('label_field', 'name') if _rel else 'name'
                _target = _rel.get('target', child.get('name', '')) if _rel else child.get('name', '')
                _built = build_label_expression('f', _lf, _target, schema)
                if _built['has_format']:
                    uses_format_label_value = True
                _view_val = _built['expression']
                child_view_grids.append(
                    f"      <div>\n"
                    f"        <ListWrapper\n"
                    f"          items={{src.{prop}.map(f => ({{\n"
                    f"            id: f.id,\n"
                    f"            value: {_view_val},\n"
                    f"            label: {_view_val},\n"
                    + record_href_line(_target, schema, 'f', '            ')
                    + f"          }}))}}\n"
                    f"          itemType=\"text\"\n"
                    f"          showTitle={{true}}\n"
                    f"          title={{tf('{child_camel}')}}\n"
                    f"        />\n"
                    f"      </div>"
                )
        elif prop in custom_view_grid_props:
            # `x-custom-component` with a `view` target on the child array property: the
            # hand-written components/{entity}/{prop}_view.tsx takes the read-only grid's
            # place and gets the rows, the grid's column definitions and the title
            # (Issue #1465). A component that renders nothing hides the child.
            child_var = safe_var_name(prop)
            child_view_grids.append(
                f"      <{to_pascal_case(prop)}View\n"
                f"        fields={{src.{prop}}}\n"
                f"        columns={{{child_var}Columns}}\n"
                f"        title={{tf('{child_camel}')}}\n"
                f"      />"
            )
        else:
            child_var = safe_var_name(prop)
            child_view_grids.append(
                f"      <div>\n"
                f"        <h2>{{tf('{child_camel}')}}</h2>\n"
                f"        <FieldsViewGrid fields={{src.{prop}}} columns={{{child_var}Columns}} />\n"
                f"      </div>"
            )

    column_variables = '\n'.join(
        f"  const {safe_var_name(c['property_name'])}Columns: GridColDef[] = use{to_pascal_case(c['property_name'])}Columns(false);"
        for c in grid_children
    )

    has_rel_links = any(rel_by_prop.get(p) for p in other_flds) or bool(reverse_oto_rels) or has_accordion_rel_links

    # AppFieldBoolean is imported unconditionally by the template but only
    # rendered by boolean_flds (readonly display, all_parent_fields) — check
    # the assembled body text so this can't drift from the code that emits it
    # (mirrors the same fix in form_upsert_context, cmd_529).
    _view_body_text = '\n'.join(filter(None, [
        all_parent_fields,
        reverse_oto_fields,
        flatten_sections,
        '\n'.join(child_view_grids),
    ]))
    uses_app_field_boolean = 'AppFieldBoolean' in _view_body_text

    # cmd_841 ruling_4: whether this entity's view page must wire up the
    # "(re)submit" server action into its entity_view_components (e.g.
    # ApprovalSection.tsx's submit button). Same detection as
    # service_context()'s submit_for_approval_action_code (x-approval.
    # submit_on declared + an approvable bridge), duplicated here rather
    # than threaded through ctx because form_view_context and
    # service_context are independent per-artifact context builders (see
    # generate.py's separate _write calls) with no shared mutable state.
    #
    # cmd_856 [変更4 corollary]: no longer requires ctx['can_create'] --
    # service_context() now also builds submit_for_approval_action_code for
    # a reservation lines-child with neither add{Parent} nor update{Parent}
    # of its own (can_create False), gated purely on
    # has_approvable_bridge + this entity's own submit_on (see that
    # function's has_approvable_bridge-and-not-can_create branch). Keeping
    # can_create here would silently under-wire the view page's submit
    # button for exactly that case.
    #
    # cmd_844: no longer computes/passes a terminal literal -- canSubmit
    # ForApproval() reads 'terminal_rejected' directly off each round row's
    # own status now (see submit_predicate.ts), so ApprovalSection.tsx has
    # no remaining use for a generation-time terminal boolean.
    submit_for_approval_needed = False
    _fv_approvable_rel = next(
        (r for r in ctx.get('one_to_one_rels', []) if r.get('target') == 'approvable'),
        None,
    )
    if _fv_approvable_rel is not None:
        _fv_submit_on_field, _ = resolve_approval_submit_on(model_def)
        if _fv_submit_on_field is not None:
            submit_for_approval_needed = True

    # cmd_865: whether this entity declares x-approval.on_withdrawn --
    # threaded through to ApprovalSection.tsx's hasOnWithdrawn prop so the
    # withdraw button is hidden for entities the server-side withdraw
    # lockout (on_withdrawn_dispatch.ts's ENTITIES_WITH_ON_WITHDRAWN) would
    # reject anyway.
    has_on_withdrawn = False
    if _fv_approvable_rel is not None:
        has_on_withdrawn = bool(
            approval_key.get_or_empty(model_def).get('on_withdrawn')
        )

    return {
        'needs_datetime_wrapper': needs_datetime_wrapper,
        'needs_image_display':    needs_image_display,
        'needs_link_display':     needs_link_display,
        'needs_single_attachment_display': needs_single_attachment_display,
        'has_rel_links':          has_rel_links,
        'needs_accordion':        needs_accordion,
        'has_box_import':         has_box_import,
        'has_comment_children':   has_comment_children,
        'comment_has_mention':    comment_has_mention,
        'has_list_children':      has_list_children or has_flatten_array,
        'has_grid_children':      bool(grid_children),
        # FieldsViewGrid is imported only when a grid child still draws it.
        'has_generated_view_grid': any(c['property_name'] not in custom_view_grid_props for c in grid_children),
        'col_fn_names':           col_fn_names,
        'view_enum_ns_hooks':     '\n'.join(enum_ns_hooks),
        'view_enum_opt_setups':   '\n'.join(enum_opt_setups + flatten_enum_opt_setups),
        'all_parent_fields':      all_parent_fields,
        # Per-field JSX in display order: the x-version-of diff renders each field with the very
        # same markup the detail screen uses.
        'ordered_field_jsx':      [{'field': f, 'jsx': jsx_by_field[f]} for f in _ordered_fields],
        'reverse_oto_fields':     reverse_oto_fields,
        'flatten_sections':       flatten_sections,
        'child_view_grids':       '\n'.join(child_view_grids),
        'column_variables':       column_variables,
        'custom_view_imports':    custom_view_imports,
        'use_dayjs':              use_dayjs,
        'uses_format_label_value': uses_format_label_value,
        'uses_decimal_format':    uses_decimal_format,
        'uses_app_field_boolean': uses_app_field_boolean,
        'submit_for_approval_needed': submit_for_approval_needed,
        'has_on_withdrawn':       has_on_withdrawn,
        'has_approval_section':   any(
            c.get('name') == 'ApprovalSection' for c in ctx.get('entity_view_components') or []
        ),
    }


# ---------------------------------------------------------------------------
# form_upsert.tsx
# ---------------------------------------------------------------------------

def _exclusive_parent_error_fields(ctx: dict, schema: dict) -> dict[str, str]:
    """First listed FK column -> label of all listed columns, for this entity
    (when it declares x-exclusive-parents) and for each child embedded on its
    form. The exactly-one-owner error carries only the first column, so the form
    uses this to name every listed column. Empty when nothing declares the key."""
    columns = [ctx.get('exclusive_parent_columns') or []]
    columns += [_exclusive_parent_all_columns(c['name'], schema) for c in ctx.get('children_data', [])]
    return {cols[0]: ', '.join(cols) for cols in columns if cols}


def form_upsert_context(ctx: dict, schema: dict) -> dict:
    parent        = ctx['parent']
    model         = ctx['model']
    parent_pascal = ctx['parent_pascal']
    parent_camel  = ctx['parent_camel']
    filtered_props = ctx['filtered_props']
    model_def     = ctx['model_def']
    parent_rels   = ctx['parent_rels']
    parent_rels_raw = ctx['parent_rels_raw']
    selector_oto_rels = ctx.get('selector_oto_rels', [])
    selector_oto_prop_names = {r['prop_name'] for r in selector_oto_rels}

    # rel_by_prop (cmd_642): built from the UNFILTERED ctx['parent_rels_raw'] /
    # ctx['selector_oto_rels'] — mirrors form_view_context exactly — so a
    # readonly relation field (excluded below from the editable
    # parent_rels_raw/selector_oto_rels lists) can still be looked up by the
    # shared _readonly_display_field renderer.
    rel_by_prop = {r['prop_name']: r for r in ctx['parent_rels_raw']}
    for _oto_r in ctx.get('selector_oto_rels', []):
        rel_by_prop[_oto_r['prop_name']] = {
            'prop_name': _oto_r['prop_name'],
            'label_field': _oto_r['label_field'],
            'label_field_is_date': _oto_r.get('label_field_is_date', False),
            'relation_name': _oto_r['relation_name'],
            'target': _oto_r['target'],
            'is_selector_oto': True,
        }

    # Readonly fields: exclude from editable field lists; render as disabled in edit mode only.
    # Relation fields (parent_rels_raw / selector_oto_rels) are filtered here too, matching
    # every other category below — without this, an x-readonly relation field renders BOTH
    # a fully-interactive AppFieldRelation (unfiltered) AND a duplicate readonly display
    # (readonly display, edit-mode only), defeating the readonly annotation entirely on
    # the interactive copy (cmd_355 finding; cmd_477e inventory_movement.
    # from_inventory_id: the unfiltered required AppFieldRelation blocked every UI-driven
    # create via native "please fill out this field" validation since the field is never
    # user-fillable per x-readonly's documented contract).
    readonly_field_names: set[str] = set(ctx.get('readonly_fields') or [])
    # Value-level lockdown: per field, the values only the system may
    # write (x-approval set_fields and/or x-write-locked-values union).
    # Used below to render the locked options as present-but-disabled in
    # enum selects, so a record's current value still displays instead of
    # the field going blank, while ordinary create/edit can never newly
    # select it.
    write_locked_values: dict = ctx.get('write_locked_values') or {}

    # x-display.form (if declared) is also the set of fields this form
    # actually renders an editable control for -- a field can stay in
    # filtered_props/the category lists below (its current value is still
    # read for submission, e.g. a system-set field round-tripped unchanged)
    # while never reaching _ordered_fields at the bottom of this function.
    # Computed here so the per-field loops can skip building *display-only*
    # side effects (the setter half of a useState destructure, an enum
    # options array, a relation's InitialOptions/SearchAction/CurrentOption/
    # PermissionDenied hooks, import-trigger flags) for such a field, while
    # still declaring its getter (needed by parent_form_data_sets and by
    # live_state_var_by_field) -- see cmd_1007 (22 unused-var lint warnings
    # traced to exactly this asymmetry: these were previously built
    # unconditionally for every category-list field regardless of whether
    # x-display.form would later drop it from the rendered form).
    _x_display_form = (model_def.get('x-display') or {}).get('form')
    _x_display_form_set = set(_x_display_form) if _x_display_form else None
    def _displayed(p: str) -> bool:
        return _x_display_form_set is None or p in _x_display_form_set

    parent_rels_raw = [
        r for r in parent_rels_raw
        if r['prop_name'] not in selector_oto_prop_names and r['prop_name'] not in readonly_field_names
    ]
    selector_oto_rels = [r for r in selector_oto_rels if r['prop_name'] not in readonly_field_names]

    # Direct-attachment FK rels (cmd_788): the UNFILTERED-by-readonly map is
    # kept for the x-readonly-fields branch below (same reason rel_by_prop
    # above is built unfiltered); the readonly-excluded list/map drives the
    # interactive SingleAttachmentUpload widget loop further down.
    direct_attachment_by_prop_all = {r['prop_name']: r for r in ctx.get('direct_attachment_rels', [])}
    direct_attachment_rels = [
        r for r in ctx.get('direct_attachment_rels', []) if r['prop_name'] not in readonly_field_names
    ]
    direct_attachment_by_prop = {r['prop_name']: r for r in direct_attachment_rels}
    attachment_type_ts = ctx.get('attachment_type_ts', 'number')

    children_raw  = ctx['children_raw']
    can_delete    = ctx['can_delete']
    selection_targets = ctx['selection_targets']

    cats = ctx['field_categories']
    EXCLUDE = {'id', 'created_at', 'updated_at', 'creator_id'}

    # Set when any autocomplete option / FormView label uses formatLabelValue —
    # the generated component must then `import { formatLabelValue } from '@/lib/_format';`.
    uses_format_label_value = False
    # Set when any readonly field uses formatDecimalDisplay — the generated
    # component must then
    # `import { formatDecimalDisplay } from '@/lib/_decimal_format';` (Prisma-free
    # — never '@/lib/_decimal' itself, which imports the Node.js Prisma client
    # as a value and would pull it into a 'use client' component's bundle).
    uses_decimal_format = False

    # mention_fields (cmd_522c): this entity's own text fields annotated
    # x-mention: true render via <MentionInput> (picker + @[user_id:<id>]
    # insertion) instead of the plain uncontrolled AppFieldText used by
    # every other text field. Pulled out of text_props before the ref-based
    # uncontrolled pattern below — MentionInput needs a controlled
    # value/onChange pair so it can insert the marker at the caret.
    mention_field_names: set[str] = set(ctx.get('mention_fields') or [])
    mention_props = [p for p in cats['text'] if p not in readonly_field_names and p in mention_field_names]

    text_props           = [p for p in cats['text']           if p not in readonly_field_names and p not in mention_field_names]
    number_props         = [p for p in cats['number']         if p not in readonly_field_names]
    # decimal_props: Decimal-backed columns. Rendered like text_props (an
    # uncontrolled ref-based <input>, string value all the way through) --
    # NOT like number_props, which uses NumberField (@base-ui/react's
    # number-field manages state as a JS `number`, defeating the whole
    # point of the string-representation decision).
    decimal_props        = [p for p in cats.get('decimal', []) if p not in readonly_field_names]
    date_time_props      = [p for p in cats['date_time']      if p not in readonly_field_names]
    image_props          = [p for p in cats['image']          if p not in readonly_field_names]
    link_uri_props       = [p for p in cats.get('link_uri', []) if p not in readonly_field_names]
    file_uri_props       = [p for p in cats.get('file_uri', []) if p not in readonly_field_names]
    boolean_props        = [p for p in cats['boolean']        if p not in readonly_field_names]
    enum_int_props       = [p for p in cats['enum_integer']   if p not in readonly_field_names]
    enum_str_props       = [p for p in cats.get('enum_string', [])  if p not in readonly_field_names]
    custom_upsert_props  = [p for p in cats['custom_upsert'] if p not in readonly_field_names]
    entity_select_props  = [p for p in cats.get('entity_select', []) if p not in readonly_field_names]

    # cmd_652: fields whose current UI value is available as a `useState`
    # variable (as opposed to text/number fields, which are uncontrolled
    # inputs read via `.Ref.current?.value`). Used below to forward every
    # live value on top of the stale DB-snapshot `src` prop when a
    # self-referential (is_self) child's candidate search runs — see the
    # is_self branch in the child-grid loop. Generic/unconditional: which
    # field (if any) a hand-written filter/validator cares about is entirely
    # its own business, not something this generator decides.
    live_state_var_by_field = {
        p: safe_var_name(p)
        for p in (
            date_time_props + boolean_props + enum_int_props + enum_str_props
            + custom_upsert_props + entity_select_props
        )
    }
    live_state_var_by_field.update(
        {r['prop_name']: safe_var_name(r['prop_name']) for r in (list(parent_rels_raw) + list(selector_oto_rels))}
    )

    rel_prop_names = {r['prop_name'] for r in parent_rels_raw}

    # ---- States / Refs ----
    text_refs = '\n'.join(f"  const {p}Ref = useRef<HTMLInputElement>(null);" for p in text_props)
    number_refs = '\n'.join(f"  const {p}Ref = useRef<HTMLInputElement>(null);" for p in number_props)
    decimal_refs = '\n'.join(f"  const {p}Ref = useRef<HTMLInputElement>(null);" for p in decimal_props)
    link_uri_refs = '\n'.join(f"  const {p}Ref = useRef<HTMLInputElement>(null);" for p in link_uri_props)
    parent_refs = '\n'.join(filter(None, [text_refs, number_refs, decimal_refs, link_uri_refs]))

    def _setter(var_name: str) -> str:
        return to_pascal_case_from_var(var_name)

    has_box_import = False

    dt_state_lines = []
    for p in date_time_props:
        sn = safe_var_name(p)
        fmt = filtered_props[p].get('format')
        if fmt == 'date':
            # Date-only: slice the UTC ISO string to "YYYY-MM-DD" then append 'T00:00:00'
            # (no timezone suffix) so dayjs parses it as local midnight, preserving the
            # calendar date regardless of timezone. Using plain "YYYY-MM-DD" would be
            # parsed as UTC midnight by JS, causing a date shift in western timezones.
            init = f"src.{p} ? dayjs(new Date(src.{p}).toISOString().slice(0, 10) + 'T00:00:00') : null"
        else:
            init = f"src.{p} ? dayjs(src.{p}) : null"
        # Setter only destructured when the field is actually displayed
        # (cmd_1007) -- an x-display.form-excluded date field's value is
        # still read (parent_form_data_sets/live_state_var_by_field), but
        # nothing ever calls its setter since no AppFieldSelect/DateTime
        # control for it is ever rendered.
        if _displayed(p):
            dt_state_lines.append(f"  const [{sn}, set{_setter(sn)}] = useState<Dayjs | null>({init});")
        else:
            dt_state_lines.append(f"  const [{sn}] = useState<Dayjs | null>({init});")
    dt_states = '\n'.join(dt_state_lines)
    img_states = '\n'.join(
        f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<string>(src.{p} || '');"
        for p in image_props
    )
    # x-uri-kind: file fields (cmd_776(3)) — same controlled-string state
    # shape as image_props; SingleAttachmentUpload (mode='url', kind='file')
    # just renders the download-link/icon display instead of an <img>.
    file_uri_states = '\n'.join(
        f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<string>(src.{p} || '');"
        for p in file_uri_props
    )
    # Direct-attachment FK fields (cmd_788): state holds the CURRENT
    # attachment descriptor (id/name/path/type), not just the FK id --
    # SingleAttachmentUpload needs name/path/type to render the existing
    # file, and createDirectAttachment (lib/attachment/direct_actions.ts)
    # returns the same descriptor shape after a new upload, so onChange can
    # replace this state directly with no extra round trip.
    direct_attachment_states = '\n'.join(
        f"  const [{safe_var_name(r['relation_name'])}, set{_setter(safe_var_name(r['relation_name']))}]"
        f" = useState<{{ id: string; name: string; path: string; type: {attachment_type_ts} }} | null>"
        f"(src.{r['relation_name']} ?? null);"
        for r in direct_attachment_rels
    )
    mention_states = '\n'.join(
        f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<string>(src.{p} ?? '');"
        for p in mention_props
    )
    bool_states = '\n'.join(
        f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<boolean>(Boolean(src.{p}));"
        for p in boolean_props
    )
    def _enum_int_state_line(p: str) -> str:
        sn = safe_var_name(p)
        init = f"useState<number | null>(src.{p} ?? null)"
        if _displayed(p):
            return f"  const [{sn}, set{_setter(sn)}] = {init};"
        return f"  const [{sn}] = {init};"
    enum_states = '\n'.join(_enum_int_state_line(p) for p in enum_int_props)
    # setter only destructured when displayed (cmd_1007) -- see date_time
    # equivalent above for the same reasoning (getter still needed for
    # parent_form_data_sets/live_state_var_by_field either way).
    def _enum_str_state_line(p: str) -> str:
        sn = safe_var_name(p)
        if _is_nullable(filtered_props.get(p, {})):
            init = f"useState<string | null>(src.{p} ?? null)"
        else:
            init = f"useState<string>(src.{p} ?? '')"
        if _displayed(p):
            return f"  const [{sn}, set{_setter(sn)}] = {init};"
        return f"  const [{sn}] = {init};"
    enum_str_states = '\n'.join(_enum_str_state_line(p) for p in enum_str_props)
    # Many-to-one: FK prop is in src type → initialize from src.{prop_name}
    # Selector OTO: FK prop is excluded from src type, but relation object is present → use src.{relation_name}?.id
    # Setter only destructured when displayed (cmd_1007) -- an
    # x-display.form-excluded relation still needs its id round-tripped for
    # submission (rel_ds below reads the getter), but nothing ever calls
    # its setter since no AppFieldRelation for it is ever rendered.
    rel_states_lines = []
    for r in parent_rels_raw:
        sn = safe_var_name(r['prop_name'])
        init = f"src.{r['prop_name']} || null"
        if _displayed(r['prop_name']):
            rel_states_lines.append(f"  const [{sn}, set{_setter(sn)}] = useState<string | null>({init});")
        else:
            rel_states_lines.append(f"  const [{sn}] = useState<string | null>({init});")
    for r in selector_oto_rels:
        sn = safe_var_name(r['prop_name'])
        init = f"src.{r['relation_name']}?.id || null"
        if _displayed(r['prop_name']):
            rel_states_lines.append(f"  const [{sn}, set{_setter(sn)}] = useState<string | null>({init});")
        else:
            rel_states_lines.append(f"  const [{sn}] = useState<string | null>({init});")
    rel_states = '\n'.join(rel_states_lines)
    def _custom_state_line(p: str) -> str:
        defn = filtered_props.get(p, {})
        if _get_actual_type(defn) == 'boolean':
            return f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<boolean>(Boolean(src.{p}));"
        return f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<string>(src.{p} ?? '');"
    custom_states = '\n'.join(_custom_state_line(p) for p in custom_upsert_props)
    entity_select_states = '\n'.join(
        f"  const [{safe_var_name(p)}, set{_setter(safe_var_name(p))}] = useState<string | null>(src.{p} || null);"
        for p in entity_select_props
    )
    all_states = '\n'.join(filter(None, [dt_states, img_states, file_uri_states, direct_attachment_states, mention_states, bool_states, enum_states, enum_str_states, rel_states, custom_states, entity_select_states]))

    # ---- Form fields (JSX) ----
    def _tf(p):
        return to_camel_case(p)

    # jsx_by_field: every rendered field's JSX keyed by field name, regardless
    # of type bucket. Final assembly order comes from x-display.form (if
    # declared) or plain schema declaration order (filtered_props) — see the
    # `all_parent_fields_jsx` assembly below. The per-type loops below only
    # decide HOW to render a field, never WHERE it lands.
    jsx_by_field: dict[str, str] = {}

    # Text fields
    for p in text_props:
        prop    = filtered_props[p]
        fk      = _tf(p)
        req     = p in (model_def.get('required') or [])
        min_len = prop.get('minLength')
        max_len = prop.get('maxLength')
        slot_str = ''
        if min_len is not None: slot_str += f'\n        minLength={{{min_len}}}'
        if max_len is not None: slot_str += f'\n        maxLength={{{max_len}}}'
        _ui_rows = (prop.get('x-ui') or {}).get('rows')
        if _ui_rows is not None:
            multiline = 'true'
            rows = str(int(_ui_rows))
        else:
            multiline = 'true' if p == 'description' else 'false'
            rows = '4' if p == 'description' else 'undefined'
        _text_width_cols = _ui_width_cols(prop)
        if _text_width_cols:
            has_box_import = True
        _text_jsx = (
            f"      <AppFieldText\n"
            f"        label={{tf('{fk}')}}\n"
            f"        inputRef={{{p}Ref}}\n"
            f"        defaultValue={{src.{p} || ''}}\n"
            f"        {'required' if req else ''}{slot_str}\n"
            f"        multiline={{{multiline}}}\n"
            f"        rows={{{rows}}}\n"
            f"      />"
        )
        jsx_by_field[p] = _maybe_box_wrap(_text_jsx, _text_width_cols)

    # Decimal fields: rendered via AppFieldText (uncontrolled, string value —
    # NOT NumberField, whose @base-ui/react/number-field state is a JS
    # `number` and would reintroduce the float rounding error the string
    # representation exists to avoid). `inputMode`/`pattern` are UI hints
    # only (mobile numeric keypad, native browser format nudge) — the actual
    # guard is DECIMAL_FIELDS in form_validation.ts/service_validation.ts.
    for p in decimal_props:
        prop = filtered_props[p]
        fk   = _tf(p)
        req  = p in (model_def.get('required') or [])
        scale = prop.get('x-decimal-scale')
        decimal_pattern = (
            r'-?\d+(\.\d{1,' + str(int(scale)) + r'})?' if scale is not None
            else r'-?\d+(\.\d+)?'
        )
        # Backslashes must be doubled to survive as literal backslashes in
        # the generated JS single-quoted string (a single `\d` in the emitted
        # source is not a recognized JS string escape and silently drops the
        # backslash, corrupting the pattern into `d+(.d{1,2})?` at runtime).
        decimal_pattern_js = decimal_pattern.replace('\\', '\\\\')
        _decimal_width_cols = _ui_width_cols(prop)
        if _decimal_width_cols:
            has_box_import = True
        _decimal_jsx = (
            f"      <AppFieldText\n"
            f"        label={{tf('{fk}')}}\n"
            f"        inputRef={{{p}Ref}}\n"
            f"        defaultValue={{src.{p} || ''}}\n"
            f"        {'required' if req else ''}\n"
            f"        slotProps={{{{ htmlInput: {{ inputMode: 'decimal', pattern: '{decimal_pattern_js}' }} }}}}\n"
            f"      />"
        )
        jsx_by_field[p] = _maybe_box_wrap(_decimal_jsx, _decimal_width_cols)

    # Mention fields (cmd_522c): x-mention: true text fields use the @picker.
    for p in mention_props:
        prop = filtered_props[p]
        fk = _tf(p)
        sn = safe_var_name(p)
        req = p in (model_def.get('required') or [])
        _ui_rows = (prop.get('x-ui') or {}).get('rows')
        rows = str(int(_ui_rows)) if _ui_rows is not None else '4'
        _mention_width_cols = _ui_width_cols(prop)
        if _mention_width_cols:
            has_box_import = True
        _mention_jsx = (
            f"      <MentionInput\n"
            f"        label={{tf('{fk}')}}\n"
            f"        value={{{sn}}}\n"
            f"        onChange={{(v) => set{_setter(sn)}(v)}}\n"
            f"        searchUsers={{(q) => searchMentionUserOptions(q, isEdit ? {{ entity: '{parent}', id: src.id }} : null)}}\n"
            f"        {'required' if req else ''}\n"
            f"        rows={{{rows}}}\n"
            f"      />"
        )
        jsx_by_field[p] = _maybe_box_wrap(_mention_jsx, _mention_width_cols)

    # x-create-inline: FK fields whose autocomplete also offers "Create new". Only
    # fields that are actually rendered get the control (a field hidden by
    # x-display.form has no autocomplete to attach it to).
    inline_create_hooks: dict[str, str] = {}
    inline_create_by_prop = {
        r['prop_name']: {
            'target': r['target'],
            'target_pascal': to_pascal_case(r['target']),
            'sn': safe_var_name(r['prop_name']),
            'setter': _setter(safe_var_name(r['prop_name'])),
            'label_fk': _tf(r['prop_name'].removesuffix('_id')),
        }
        for r in parent_rels_raw
        if r.get('create_inline') and _displayed(r['prop_name'])
    }

    def _autocomplete_rel_jsx(prop_name: str, target: str, required: bool) -> str:
        label_base    = prop_name.removesuffix('_id')
        label_fk      = _tf(label_base)
        state_name    = safe_var_name(prop_name)
        setter        = _setter(state_name)
        target_pascal = to_pascal_case(target)
        search_var    = f'{state_name}SearchAction'
        initial_var   = f'{state_name}InitialOptions'
        current_var   = f'{state_name}CurrentOption'
        denied_var    = f'{state_name}PermissionDenied'
        inline = inline_create_by_prop.get(prop_name)
        if inline:
            # The record created in the dialog is selected through its own option, which may
            # be outside the initial list and the current search results. The notice stays
            # even if the user then picks another record: the created record exists either way.
            created_var = f"{state_name}CreatedOption"
            current_expr = f"{created_var} && {created_var}.id === {state_name} ? {created_var} : {current_var}"
            inline_props = (
                f"        onCreateNew={{{state_name}CanCreate ? () => set{setter}CreateOpen(true) : undefined}}\n"
                f"        createdNotice={{{created_var} ? tc('createdInlineNotice', {{ entity: tf('{label_fk}') }}) : null}}\n"
            )
        else:
            current_expr = current_var
            inline_props = ''
        return (
            f"      <AppFieldRelation\n"
            f"        label={{tf('{label_fk}')}}\n"
            f"        value={{{state_name}}}\n"
            f"        onChange={{(id) => set{setter}(id)}}\n"
            f"        searchAction={{{search_var}}}\n"
            f"        initialOptions={{{initial_var}}}\n"
            f"        currentOption={{{current_expr}}}\n"
            f"        href={{{state_name} ? `/{target}/view/${{{state_name}}}` : null}}\n"
            f"        required={{{'true' if required else 'false'}}}\n"
            f"        permissionDenied={{{denied_var}}}\n"
            f"{inline_props}"
            f"      />"
        )

    # Relationship fields (Autocomplete) — many-to-one and selector OTO
    for r in parent_rels_raw:
        _rel_width_cols = _ui_width_cols(filtered_props.get(r['prop_name'], {}))
        if _rel_width_cols:
            has_box_import = True
        _rel_jsx = _autocomplete_rel_jsx(r['prop_name'], r['target'], bool(r.get('required')))
        jsx_by_field[r['prop_name']] = _maybe_box_wrap(_rel_jsx, _rel_width_cols)
    for r in selector_oto_rels:
        # Selector OTO: required = FK is not nullable
        _rel_width_cols = _ui_width_cols(filtered_props.get(r['prop_name'], {}))
        if _rel_width_cols:
            has_box_import = True
        _rel_jsx = _autocomplete_rel_jsx(r['prop_name'], r['target'], not r.get('nullable', True))
        jsx_by_field[r['prop_name']] = _maybe_box_wrap(_rel_jsx, _rel_width_cols)

    # Number fields
    for p in number_props:
        prop   = filtered_props[p]
        fk     = _tf(p)
        req    = p in (model_def.get('required') or [])
        mn     = prop.get('minimum', 0)
        mx     = prop.get('maximum', 2147483647)  # JS max safe int / float
        is_float = _get_actual_type(prop) == 'number'
        step_str = '\n        step={0.01}' if is_float else ''
        jsx_by_field[p] = (
            f"      <NumberField\n"
            f"        label={{tf('{fk}')}}\n"
            f"        inputRef={{{p}Ref}}\n"
            # `??` (not `||`): build_context.py:_default_value() now seeds a
            # real Prisma @default(N) for number fields (cmd_594), and a
            # falsy-but-valid `0` default must still render -- `0 ||
            # undefined` would silently blank it back out.
            f"        defaultValue={{src.{p} ?? undefined}}\n"
            f"        {'required' if req else ''}\n"
            f"        min={{{mn}}}\n"
            f"        max={{{mx}}}{step_str}\n"
            f"      />"
        )

    # DateTime fields
    for p in date_time_props:
        prop    = filtered_props[p]
        fk      = _tf(p)
        req     = p in (model_def.get('required') or [])
        sn      = safe_var_name(p)
        setter  = _setter(sn)
        fmt     = prop.get('format')
        show_date_str = '\n        show_date={false}' if fmt == 'time' else ''
        show_time_str = '\n        show_time={false}' if fmt == 'date' else ''
        jsx_by_field[p] = (
            f"      <DateTimeWrapper\n"
            f"        label={{tf('{fk}')}} {show_date_str}{show_time_str}\n"
            f"        date_time={{{sn} ? {sn}.toDate() : null}}\n"
            f"        {'required' if req else ''}\n"
            f"        onChange={{(newValue: dayjs.Dayjs | null) => set{setter}(newValue)}}\n"
            f"      />"
        )

    # Image fields
    for p in image_props:
        fk     = _tf(p)
        sn     = safe_var_name(p)
        setter = _setter(sn)
        # ImageUpload's own `label` prop is an i18n KEY it translates itself
        # (`tf(label)` inside the component, default 'imageUrl') -- unlike
        # sibling fields above whose `label={tf('{fk}')}` passes already-
        # translated text. Passing the field's own key here (not a `tf(...)`
        # call) is what actually varies the rendered label per field --
        # omitting it left every image field silently labelled "Image Url"
        # regardless of its real name, breaking any UI lookup keyed on the
        # field's real label.
        jsx_by_field[p] = f"      <ImageUpload\n        value={{{sn}}}\n        onChange={{set{setter}}}\n        label={{'{fk}'}}\n      />"

    # x-uri-kind: file fields: SingleAttachmentUpload in mode='url', kind='file'
    # is an editable URL field that shows a link once a URL is entered. It does
    # not upload; stored files go through the attachment fields.
    for p in file_uri_props:
        fk     = _tf(p)
        sn     = safe_var_name(p)
        setter = _setter(sn)
        jsx_by_field[p] = (
            f"      <SingleAttachmentUpload\n"
            f"        mode=\"url\"\n"
            f"        kind=\"file\"\n"
            f"        value={{{sn}}}\n"
            f"        onChange={{set{setter}}}\n"
            f"        label={{'{fk}'}}\n"
            f"      />"
        )

    # Direct-attachment FK fields: x-relationship type:direct.
    # SingleAttachmentUpload in mode='fk': uploads via /api/upload (which
    # answers the new attachment id), then createDirectAttachment()
    # (lib/attachment/direct_actions.ts) records the attachment type and
    # returns {id, name, path, type}; onChange replaces the whole descriptor.
    # The submitted form field carries only the id, like every other FK field.
    for r in direct_attachment_rels:
        prop_name = r['prop_name']
        fk = _tf(r['relation_name'])
        sn = safe_var_name(r['relation_name'])
        setter = _setter(sn)
        jsx_by_field[prop_name] = (
            f"      <SingleAttachmentUpload\n"
            f"        mode=\"fk\"\n"
            f"        value={{{sn}}}\n"
            f"        onChange={{set{setter}}}\n"
            f"        createAttachment={{createDirectAttachment}}\n"
            f"        label={{'{fk}'}}\n"
            f"      />"
        )

    # x-uri-kind: link fields — rendered as a plain URL-typed text input
    # (uncontrolled ref, same pattern as text_props), NOT the ImageUpload
    # widget image_props gets: the display side (AppFieldExternalLink /
    # DataGrid link cell) already treats these as a plain external URL, not
    # an uploadable image, so the input side must match (cmd_771).
    for p in link_uri_props:
        prop    = filtered_props[p]
        fk      = _tf(p)
        req     = p in (model_def.get('required') or [])
        max_len = prop.get('maxLength')
        slot_str = f'\n        maxLength={{{max_len}}}' if max_len is not None else ''
        _link_width_cols = _ui_width_cols(prop)
        if _link_width_cols:
            has_box_import = True
        _link_jsx = (
            f"      <AppFieldText\n"
            f"        label={{tf('{fk}')}}\n"
            f"        inputRef={{{p}Ref}}\n"
            f"        defaultValue={{src.{p} || ''}}\n"
            f"        {'required' if req else ''}{slot_str}\n"
            f"        slotProps={{{{ htmlInput: {{ type: 'url' }} }}}}\n"
            f"      />"
        )
        jsx_by_field[p] = _maybe_box_wrap(_link_jsx, _link_width_cols)

    # Boolean fields
    for p in boolean_props:
        fk     = _tf(p)
        sn     = safe_var_name(p)
        setter = _setter(sn)
        jsx_by_field[p] = (
            f"      <AppFieldBoolean\n"
            f"        label={{tf('{fk}')}}\n"
            f"        checked={{{sn}}}\n"
            f"        onChange={{(e) => set{setter}(e.target.checked)}}\n"
            f"      />"
        )

    # Enum integer fields
    enum_ns_set   = set()
    enum_ns_hooks = []
    enum_opt_setups = []
    rel_opt_setups  = []

    for p in enum_int_props:
        prop      = filtered_props[p]
        fk        = _tf(p)
        sn        = safe_var_name(p)
        setter    = _setter(sn)
        opts_var  = f'{sn}Options'
        enum_vals = prop.get('enum', [])
        ns        = prop.get('x-enum-namespace')
        # A non-nullable enum field (Prisma NOT NULL, possibly with a
        # `@default(...)` that keeps it out of json_schema `required:`) can
        # never be legally cleared, so it's validated like a required field
        # even when the schema doesn't list it (cmd_472/R-2; see
        # validation_context._is_select_like).
        req       = p in (model_def.get('required') or []) or not _is_nullable(prop)
        _locked_vals = set(write_locked_values.get(p) or [])

        if ns and _displayed(p) and ns not in enum_ns_set:
            enum_ns_set.add(ns)
            enum_ns_hooks.append(f"  const t{ns} = useTranslations('{ns}');")

        if ns:
            opts = ', '.join(
                (lambda _resolved: (
                    f"{{ value: {_resolved}, "
                    f"label: t{ns}('{(v.lower()[0]+v[1:] if isinstance(v,str) and not str(v).lstrip('-').isdigit() else str(v))}')"
                    f"{', disabled: true' if _resolved in _locked_vals else ''} }}"
                ))(v if isinstance(v, (int, float)) else (i if not str(v).lstrip('-').isdigit() else int(v)))
                for i, v in enumerate(enum_vals)
            )
        else:
            opts = ', '.join(
                _int_enum_option(v, i, disabled=(v if isinstance(v, (int, float)) else i) in _locked_vals)
                for i, v in enumerate(enum_vals)
            )
        # Options array is display-only (only ever referenced from the
        # AppFieldSelect JSX below) -- skip emitting it when x-display.form
        # excludes this field, matching the setter half of its state line
        # above (cmd_1007).
        if _displayed(p):
            enum_opt_setups.append(f"  const {opts_var} = [{opts}];")

        _enum_int_width_cols = _ui_width_cols(prop)
        if _enum_int_width_cols:
            has_box_import = True
        _enum_int_jsx = (
            f"      <AppFieldSelect\n"
            f"        options={{{opts_var}}}\n"
            f"        value={{{opts_var}.find((o) => o.value === {sn}) ?? null}}\n"
            f"        onChange={{(newValue) => set{setter}(newValue)}}\n"
            f"        label={{tf('{fk}')}}\n"
            f"        {'required' if req else ''}\n"
            f"      />"
        )
        jsx_by_field[p] = _maybe_box_wrap(_enum_int_jsx, _enum_int_width_cols)

    timezone_select_props: list[str] = []
    # Enum string fields (string discriminator with fixed enum values)
    for p in enum_str_props:
        prop      = filtered_props[p]
        fk        = _tf(p)
        sn        = safe_var_name(p)
        setter    = _setter(sn)
        opts_var  = f'{sn}Options'
        enum_vals = prop.get('enum', [])
        # See the enum_int_props loop above (cmd_472/R-2): a non-nullable
        # enum field is validated as required even if a Prisma default
        # keeps it out of json_schema `required:`.
        req       = p in (model_def.get('required') or []) or not _is_nullable(prop)
        native_ns = _native_enum_ns(prop)
        _locked_vals = set(write_locked_values.get(p) or [])

        if native_ns == TIMEZONE_ENUM_NAMESPACE:
            # The time zone picker owns its options and labels (enum members + the Timezone
            # dictionary namespace), so no option array or translation hook is emitted here.
            if _displayed(p):
                timezone_select_props.append(p)
            _tz_on_change = (
                f"onChange={{(newValue) => set{setter}(newValue)}}"
                if _is_nullable(prop)
                else f"onChange={{(newValue) => set{setter}(newValue ?? '')}}"
            )
            _tz_width_cols = _ui_width_cols(prop)
            if _tz_width_cols:
                has_box_import = True
            _tz_jsx = (
                f"      <TimeZoneSelect\n"
                f"        value={{{sn}}}\n"
                f"        {_tz_on_change}\n"
                f"        label={{tf('{fk}')}}\n"
                f"        {'required' if req else ''}\n"
                f"      />"
            )
            jsx_by_field[p] = _maybe_box_wrap(_tz_jsx, _tz_width_cols)
            continue

        if native_ns:
            if _displayed(p) and native_ns not in enum_ns_set:
                enum_ns_set.add(native_ns)
                enum_ns_hooks.append(f"  const t{native_ns} = useTranslations('{native_ns}');")
            opts = ', '.join(
                f"{{ value: '{v}', label: t{native_ns}('{_native_enum_key(v)}')"
                f"{', disabled: true' if v in _locked_vals else ''} }}"
                for v in enum_vals
            )
        else:
            opts = ', '.join(
                f"{{ value: '{v}', label: '{v}'{', disabled: true' if v in _locked_vals else ''} }}"
                for v in enum_vals
            )
        # Options array is display-only -- see the enum_int_props loop
        # above for the same guard and reasoning (cmd_1007).
        if _displayed(p):
            enum_opt_setups.append(f"  const {opts_var} = [{opts}];")

        _enum_str_width_cols = _ui_width_cols(prop)
        if _enum_str_width_cols:
            has_box_import = True
        # Nullable → pass the cleared (null) value straight through so an
        # explicit NULL reaches the server. Non-nullable → fall back to ''
        # so the missing-value check in form_validation.ts (isMissingValue)
        # catches it before submit (cmd_472/R-2).
        _enum_str_on_change = (
            f"onChange={{(newValue) => set{setter}(newValue)}}"
            if _is_nullable(prop)
            else f"onChange={{(newValue) => set{setter}(newValue ?? '')}}"
        )
        _enum_str_jsx = (
            f"      <AppFieldSelect\n"
            f"        options={{{opts_var}}}\n"
            f"        value={{{opts_var}.find((o) => o.value === {sn}) ?? null}}\n"
            f"        {_enum_str_on_change}\n"
            f"        label={{tf('{fk}')}}\n"
            f"        {'required' if req else ''}\n"
            f"      />"
        )
        jsx_by_field[p] = _maybe_box_wrap(_enum_str_jsx, _enum_str_width_cols)

    # For each many-to-one (and selector OTO) relation, emit:
    #   - {prop}InitialOptions  : useMemo over the limited initial set (initial{Target}s)
    #   - {prop}SearchAction    : useCallback that delegates to search{Target}Options and
    #                             remaps full records to {id, label} using the rel's label_field
    #   - {prop}CurrentOption   : useMemo over src.{relation_name} for the resolved label
    any_ctx_fields = False
    for r in list(parent_rels_raw) + list(selector_oto_rels):
        prop_name     = r['prop_name']
        target        = r['target']
        target_pascal = to_pascal_case(target)
        label_field   = r.get('label_field', 'name')
        rel_name      = prop_name.removesuffix('_id') if prop_name.endswith('_id') else prop_name
        sn            = safe_var_name(prop_name)
        initial_var   = f'{sn}InitialOptions'
        search_var    = f'{sn}SearchAction'
        current_var   = f'{sn}CurrentOption'
        denied_var    = f'{sn}PermissionDenied'
        prop_initial  = f'initial{target_pascal}s'
        prop_search   = f'search{target_pascal}Options'

        label_built = build_label_expression('item', label_field, target, schema)
        current_built = build_label_expression(f'src.{rel_name}', label_field, target, schema)
        # label_built/current_built['expression'] are only ever referenced
        # from the rel_opt_setups blocks below, which themselves are only
        # emitted when displayed (cmd_1007) -- gate the import trigger the
        # same way.
        if label_built['has_format'] and _displayed(prop_name):
            uses_format_label_value = True

        # DP-3 (cmd_377/379): forward callerEntity + selected sibling-field
        # values into the target's autocomplete filter hook (context param
        # on search{Target}Options), but only for FK fields that carry an
        # 'x-autocomplete-context' annotation — every other FK's call site
        # (the overwhelming majority) is byte-for-byte unchanged.
        ctx_fields = r.get('autocomplete_context_fields') or []
        if ctx_fields:
            any_ctx_fields = True
            form_values_entries = ', '.join(f'{f}: {safe_var_name(f)}' for f in ctx_fields)
            search_call_args = (
                f"query, includeIds, 50, "
                f"{{ callerEntity: '{parent}', formValues: {{ {form_values_entries} }} }}"
            )
            search_deps = ''.join(f', {safe_var_name(f)}' for f in ctx_fields)
        else:
            search_call_args = "query, includeIds"
            search_deps = ''

        if ctx_fields:
            # cmd_830: EntityAutocomplete shows `initialOptions` verbatim
            # whenever the input is empty (i.e. before the user types a
            # query) -- see components/_standard/EntityAutocomplete.tsx.
            # For a context-filtered relation, the static `initial{Target}s`
            # server fetch has no way to know the sibling context value (it
            # runs once at page load, before the user has picked anything),
            # so that default browse list is UNFILTERED even though the
            # typed-search path (`{search_var}` above) correctly narrows via
            # filterAutocompleteOptions(). A user could pick an
            # out-of-context candidate straight from that stale default list
            # without ever triggering the filter. Re-fetch through the same
            # context-aware search action (empty query -- searchXOptions
            # still applies accessAnd + the custom filterAutocompleteOptions
            # narrowing, just without a text-token restriction) whenever the
            # context value changes, so the default list is exactly as
            # narrow as the typed-search results. Seeded from the static
            # server fetch so the field isn't empty for the one render
            # before the effect resolves.
            # rel_opt_setups' hooks (InitialOptions/PermissionDenied/
            # SearchAction/CurrentOption) are only ever referenced from
            # the AppFieldRelation JSX -- skip building them entirely when
            # x-display.form excludes this relation (cmd_1007). The base
            # getter/setter state line above already handles displayed-vs-
            # not on its own.
            if _displayed(prop_name):
                rel_opt_setups.append(
                    f"  const [{initial_var}, set{_setter(sn)}InitialOptions] = useState(() => ({prop_initial} ?? []).map((item) => ({{\n"
                    f"    id: item.id,\n"
                    f"    label: {label_built['expression']},\n"
                    f"  }})));\n"
                    f"  const {denied_var} = Boolean({prop_initial}PermissionDenied);\n"
                    f"  const {search_var} = useCallback(async (query: string, includeIds: string[]) => {{\n"
                    f"    const rows = (await {prop_search}?.({search_call_args})) ?? [];\n"
                    f"    return rows.map((item) => ({{ id: item.id, label: {label_built['expression']} }}));\n"
                    f"  }}, [{prop_search}{search_deps}]);\n"
                    f"  useEffect(() => {{\n"
                    f"    let cancelled = false;\n"
                    f"    {search_var}('', []).then((rows) => {{ if (!cancelled) set{_setter(sn)}InitialOptions(rows); }});\n"
                    f"    return () => {{ cancelled = true; }};\n"
                    f"  }}, [{search_var}]);\n"
                    f"  const {current_var} = useMemo(() => (\n"
                    f"    src.{rel_name} ? {{ id: src.{rel_name}.id, label: {current_built['expression']} }} : null\n"
                    f"  ), [src.{rel_name}]);"
                )
        elif _displayed(prop_name):
            rel_opt_setups.append(
                f"  const {initial_var} = useMemo(() => ({prop_initial} ?? []).map((item) => ({{\n"
                f"    id: item.id,\n"
                f"    label: {label_built['expression']},\n"
                f"  }})), [{prop_initial}]);\n"
                # The page (a Server Component) computes this flag from
                # initial{Target}s's permissionDenied marker and passes it as its
                # own boolean prop — a non-index property attached to an array
                # does not survive the Server-to-Client Component serialization
                # boundary, so it cannot be read back off {prop_initial} here.
                f"  const {denied_var} = Boolean({prop_initial}PermissionDenied);\n"
                f"  const {search_var} = useCallback(async (query: string, includeIds: string[]) => {{\n"
                f"    const rows = (await {prop_search}?.({search_call_args})) ?? [];\n"
                f"    return rows.map((item) => ({{ id: item.id, label: {label_built['expression']} }}));\n"
                f"  }}, [{prop_search}{search_deps}]);\n"
                f"  const {current_var} = useMemo(() => (\n"
                f"    src.{rel_name} ? {{ id: src.{rel_name}.id, label: {current_built['expression']} }} : null\n"
                f"  ), [src.{rel_name}]);"
            )

        # x-create-inline: state for the dialog, the record created through it, and a
        # one-time check of the user's create permission on the target. The control is
        # shown only once that check says yes; the server action stays the authority.
        inline = inline_create_by_prop.get(prop_name)
        if inline:
            _isn, _ist = inline['sn'], inline['setter']
            inline_create_hooks[prop_name] = (
                f"  const [{_isn}CreateOpen, set{_ist}CreateOpen] = useState(false);\n"
                f"  const [{_isn}CreatedOption, set{_ist}CreatedOption] = useState<EntityOption | null>(null);\n"
                f"  const [{_isn}CanCreate, set{_ist}CanCreate] = useState(false);\n"
                f"  useEffect(() => {{\n"
                f"    let cancelled = false;\n"
                f"    can{inline['target_pascal']}BeCreatedInline().then((ok) => {{ if (!cancelled) set{_ist}CanCreate(ok); }}).catch(() => {{}});\n"
                f"    return () => {{ cancelled = true; }};\n"
                f"  }}, []);"
            )


    # Entity select fields (static options embedded in the file)
    entity_select_opt_setups = []
    entity_select_options = ctx.get('entity_select_options', [])
    for p in entity_select_props:
        fk      = _tf(p)
        sn      = safe_var_name(p)
        setter  = _setter(sn)
        req     = p in (model_def.get('required') or [])
        opts_var = f'{sn}Options'
        opts_items = ', '.join(
            f"{{ value: '{o['value']}', label: te('{o['key']}') }}"
            for o in entity_select_options
        )
        entity_select_opt_setups.append(f"  const {opts_var} = [{opts_items}];")
        jsx_by_field[p] = (
            f"      <AppFieldSelect\n"
            f"        options={{{opts_var}}}\n"
            f"        value={{{opts_var}.find((o) => o.value === {sn}) ?? null}}\n"
            f"        onChange={{(newValue) => set{setter}(newValue)}}\n"
            f"        label={{tf('{fk}')}}\n"
            f"        {'required' if req else ''}\n"
            f"      />"
        )

    # Custom upsert fields
    for p in custom_upsert_props:
        comp  = to_pascal_case(p)
        sn    = safe_var_name(p)
        setter = _setter(sn)
        jsx_by_field[p] = f"      <{comp} value={{{sn}}} onChange={{set{setter}}} isEdit={{isEdit}} />"

    # Readonly fields: displayed as readOnly in edit mode, omitted in new mode.
    # Rendered via the same shared _readonly_display_field renderer FormView
    # uses for every one of its (always read-only) fields (cmd_642) — before
    # this fix, every readonly field here was hand-rolled as a type-blind
    # `String(src.field)` TextField regardless of type, which for a FK
    # showed the raw id under a nonexistent i18n key instead of the
    # resolved labelField value, and for an enum field showed the raw
    # untranslated code instead of its translated label. Ordered the same
    # as every other field (schema declaration order, or x-display.form) —
    # no longer forced to the trailing position.
    for _ro_fn in readonly_field_names:
        if _ro_fn not in filtered_props:
            continue
        _ro_built = _readonly_display_field(
            _ro_fn, filtered_props, rel_by_prop, schema, enum_ns_set, indent="        ",
            direct_attachment_by_prop=direct_attachment_by_prop_all,
        )
        enum_ns_hooks.extend(_ro_built['ns_hooks'])
        enum_opt_setups.extend(_ro_built['opt_setups'])
        if _ro_built['uses_format_label_value']:
            uses_format_label_value = True
        if _ro_built['uses_decimal_format']:
            uses_decimal_format = True
        _ro_field_width_cols = _ui_width_cols(filtered_props.get(_ro_fn, {}))
        if _ro_field_width_cols:
            has_box_import = True
        jsx_by_field[_ro_fn] = (
            f"      {{isEdit && (\n"
            f"{_maybe_box_wrap(_ro_built['jsx'], _ro_field_width_cols)}\n"
            f"      )}}"
        )

    # Display order: x-display.form (if declared) takes the declared order;
    # otherwise plain schema declaration order (filtered_props preserves
    # dict insertion order). The type-bucket concatenation that used to
    # override this (text -> mention -> entity_select -> rel -> num ->
    # enum_int -> enum_str -> bool -> dt -> img -> custom -> readonly) is
    # gone — the writer's declared order is authoritative.
    # (_x_display_form itself is computed at the top of this function.)
    if _x_display_form:
        _ordered_fields = [f for f in _x_display_form if f in jsx_by_field]
    else:
        _ordered_fields = [f for f in filtered_props if f in jsx_by_field]
    all_parent_fields_jsx = '\n'.join(jsx_by_field[f] for f in _ordered_fields)

    # x-create-inline: only a field whose autocomplete was actually rendered with the create
    # control keeps its state, imports and dialog (a field a later renderer replaced, such as a
    # read-only one, shows no control, so nothing for it is emitted).
    inline_create_used = {
        prop: item for prop, item in inline_create_by_prop.items()
        if f"onCreateNew={{{item['sn']}CanCreate" in all_parent_fields_jsx
    }
    rel_opt_setups.extend(inline_create_hooks[prop] for prop in inline_create_used if prop in inline_create_hooks)
    inline_create_imports = '\n'.join(
        ["import type { EntityOption } from '@/components/_standard/EntityAutocomplete';"] * bool(inline_create_used)
        + [
            line
            for target in dict.fromkeys(i['target'] for i in inline_create_used.values())
            for line in (
                f"import {to_pascal_case(target)}InlineCreateDialog from '@/components/{target}/InlineCreateDialog';",
                f"import {{ can{to_pascal_case(target)}BeCreatedInline }} from '@/lib/{target}/inline_create';",
            )
        ]
    )
    # Rendered beside the form, never inside it: the dialog holds its own <form>, and a
    # React submit event bubbles through the portal to a parent form's onSubmit.
    inline_create_dialogs_jsx = '\n'.join(
        f"      <{i['target_pascal']}InlineCreateDialog\n"
        f"        open={{{i['sn']}CreateOpen}}\n"
        f"        onClose={{() => set{i['setter']}CreateOpen(false)}}\n"
        f"        onCreated={{async (id) => {{\n"
        f"          const rows = await {i['sn']}SearchAction('', [id]);\n"
        f"          set{i['setter']}CreatedOption(rows.find((o) => o.id === id) ?? {{ id, label: id }});\n"
        f"          set{i['setter']}(id);\n"
        f"          set{i['setter']}CreateOpen(false);\n"
        f"        }}}}\n"
        f"      />"
        for i in inline_create_used.values()
    )

    # ---- FormData sets ----
    text_ds  = '\n'.join(f"    formData.set('{p}', {p}Ref.current?.value || '');" for p in text_props)
    def _entity_select_fds_line(p: str) -> str:
        var = safe_var_name(p)
        if _is_nullable(filtered_props.get(p, {})):
            return f"    if ({var}) formData.set('{p}', {var});"
        return f"    formData.set('{p}', {var} || '');"
    entity_select_ds = '\n'.join(_entity_select_fds_line(p) for p in entity_select_props)
    num_ds   = '\n'.join(f"    formData.set('{p}', {p}Ref.current?.value || '');" for p in number_props)
    decimal_ds = '\n'.join(f"    formData.set('{p}', {p}Ref.current?.value || '');" for p in decimal_props)
    dt_ds_parts = []
    for p in date_time_props:
        sn = safe_var_name(p)
        if filtered_props[p].get('format') == 'date':
            # Date-only: send as YYYY-MM-DD so new Date() parses it as UTC midnight,
            # matching the @db.Date column and avoiding timezone shift (e.g. JST → prev day).
            dt_ds_parts.append(f"    formData.set('{p}', {sn}?.format('YYYY-MM-DD') || '');")
        else:
            dt_ds_parts.append(f"    formData.set('{p}', {sn}?.toISOString() || '');")
    dt_ds = '\n'.join(dt_ds_parts)
    img_ds   = '\n'.join(f"    formData.set('{p}', {safe_var_name(p)});" for p in image_props)
    link_uri_ds = '\n'.join(f"    formData.set('{p}', {p}Ref.current?.value || '');" for p in link_uri_props)
    file_uri_ds = '\n'.join(f"    formData.set('{p}', {safe_var_name(p)});" for p in file_uri_props)
    mention_ds = '\n'.join(f"    formData.set('{p}', {safe_var_name(p)});" for p in mention_props)
    def _direct_attachment_fds_line(r: dict) -> str:
        # Submits only the id -- the entity's own service.ts/actions.ts write
        # path treats {{ prop_name }} as a plain scalar FK column already
        # (parent_prop_infos in build_context.py includes it generically, no
        # generator change needed there -- see get_direct_attachment_fk_props'
        # docstring). Same optional/required convention as _rel_fds_line above.
        var = safe_var_name(r['relation_name'])
        if not r.get('required'):
            return f"    if ({var}) formData.set('{r['prop_name']}', {var}.id);"
        return f"    formData.set('{r['prop_name']}', {var}?.id || '');"
    direct_attachment_ds = '\n'.join(_direct_attachment_fds_line(r) for r in direct_attachment_rels)
    def _rel_fds_line(r: dict) -> str:
        var = safe_var_name(r['prop_name'])
        # parent_rels_raw entries carry a 'required' key; selector_oto_rels entries carry 'nullable'.
        is_optional = r.get('nullable', False) or not r.get('required', True)
        if is_optional:
            return f"    if ({var}) formData.set('{r['prop_name']}', {var});"
        return f"    formData.set('{r['prop_name']}', {var} || '');"
    rel_ds   = '\n'.join(_rel_fds_line(r) for r in list(parent_rels_raw) + list(selector_oto_rels))
    bool_ds  = '\n'.join(f"    formData.set('{p}', {safe_var_name(p)}.toString());" for p in boolean_props)
    def _enum_int_fds_line(p: str) -> str:
        var = safe_var_name(p)
        if _is_nullable(filtered_props.get(p, {})):
            # Nullable → omit the key entirely when cleared, matching the
            # rel/entity_select convention: data.get() then naturally
            # returns null instead of the string 'null' (cmd_472/R-2).
            return f"    if ({var} !== null) formData.set('{p}', String({var}));"
        return f"    formData.set('{p}', {var} !== null ? String({var}) : '');"
    enum_ds      = '\n'.join(_enum_int_fds_line(p) for p in enum_int_props)
    def _enum_str_fds_line(p: str) -> str:
        var = safe_var_name(p)
        if _is_nullable(filtered_props.get(p, {})):
            return f"    if ({var}) formData.set('{p}', {var});"
        return f"    formData.set('{p}', {var});"
    enum_str_ds  = '\n'.join(_enum_str_fds_line(p) for p in enum_str_props)
    def _custom_form_data_line(p: str) -> str:
        defn = filtered_props.get(p, {})
        if _get_actual_type(defn) == 'boolean':
            return f"    formData.set('{p}', {safe_var_name(p)}.toString());"
        return f"    formData.set('{p}', {safe_var_name(p)});"
    cust_ds  = '\n'.join(_custom_form_data_line(p) for p in custom_upsert_props)
    parent_form_data_sets = '\n'.join(filter(None, [text_ds, mention_ds, entity_select_ds, rel_ds, num_ds, decimal_ds, enum_ds, enum_str_ds, bool_ds, dt_ds, img_ds, link_uri_ds, file_uri_ds, direct_attachment_ds, cust_ds]))

    # ---- Children analysis ----
    # Use the pre-filtered embedded_ch from build_context (passed as non_comment_ch in ctx).
    # Excludes independent mandatory-FK list children (have own pages; shown read-only).
    # Includes non-independent mandatory-FK list children (no own page; full CRUD via text list).
    # Includes m2m and optional-FK list children (use_connect=True; autocomplete add/delete).
    non_comment_ch = ctx['non_comment_ch']

    # Independent mandatory-FK list children are excluded from non_comment_ch (embedded_ch)
    # but per spec must still be shown read-only in FormUpsert (isEdit-guarded, no add/delete).
    children_data_all = ctx.get('children_data', [])
    indep_list_ch = [
        c for c in children_data_all
        if c.get('output_type') == 'list'
        and c.get('is_independent')
        and not c.get('use_connect')
    ]
    has_indep_list_children = bool(indep_list_ch)
    has_commentable_fu   = ctx.get('has_commentable', False)
    commentable_rel_name_fu = ctx.get('commentable_rel_name', 'commentable')
    if has_commentable_fu:
        comment_children = [{'bridge': True, 'property_name': commentable_rel_name_fu}]
    else:
        comment_children = [c for c in children_raw if c.get('output_type') == 'comments']
    has_comment_children = bool(comment_children)
    # comment_has_mention (cmd_538): whether the shared `comment` model has an
    # x-mention field, computed once upstream (context.py/build_context.py) and
    # already available on the master ctx — read here (not re-derived) so this
    # stays in lockstep with the same flag form_view_context()/types.ts.jinja2
    # already gate on. Drives searchUsers/renderMessage wiring below, so
    # comment-compose/edit boxes on the edit page get mention support too, not
    # just the read-only view page (cmd_522c only wired form_view.tsx.jinja2 —
    # see docs/knowledge/mention-system.md's cmd_538 section for why that left
    # the edit page's CommentListWrapper both un-suggestable and un-linked).
    comment_has_mention_fu = ctx.get('comment_has_mention', False)
    has_children = bool(non_comment_ch)
    has_many_to_many = any((c.get('relationship') or {}).get('type') == 'many-to-many' for c in children_raw)
    has_many_to_one = bool(parent_rels_raw) or bool(selector_oto_rels)

    # Grid children whose array property declares `x-custom-component` with an `upsert`
    # target: a hand-written component (components/{entity}/{prop}.tsx) replaces the
    # generated editable grid on the form. It takes the grid's place and keeps the grid's
    # ref contract (`getFields()`), so row serialization and validation are unchanged.
    custom_grid_props = {
        c['property_name'] for c in non_comment_ch
        if c.get('output_type') != 'list'
        and (c.get('relationship') or {}).get('type') != 'many-to-many'
        and isinstance(c.get('custom_component'), dict)
        and 'upsert' in (c['custom_component'].get('target') or [])
    }

    # Column fn names (grid children only)
    col_fn_names = [
        f"use{to_pascal_case(c['property_name'])}Columns"
        for c in non_comment_ch
        if c.get('output_type') not in ('list', None) or c.get('output_type') is None
        if c.get('output_type') != 'list' and (c.get('relationship') or {}).get('type') != 'many-to-many'
    ]

    # Independent grid-style children (own x-generate, output_type != 'list') are
    # read-only from the parent too, same as indep_list_ch above -- only the
    # child's own CRUD route/actions may write it (cmd_1047 "Otsu" ruling,
    # issue #520/PR#528 follow-up). col_fn_names above is computed from the
    # UNNARROWED non_comment_ch on purpose: the read-only rendering built for
    # these children below still needs their use{Prop}Columns hook imported.
    # Every loop from here on, though, must not treat them as part of the
    # editable/writable grid machinery -- narrow non_comment_ch now so each
    # remaining site (child_variables, child_grid_setup, child_entity_rel_opt,
    # child_form_data_handling, params, child_grid_components, ...) picks this
    # up for free without needing its own separate exclusion.
    readonly_indep_grid_ch = [
        c for c in non_comment_ch
        if c.get('is_independent') and not c.get('use_connect')
    ]
    has_readonly_indep_grid_ch = bool(readonly_indep_grid_ch)
    non_comment_ch = [c for c in non_comment_ch if c not in readonly_indep_grid_ch]

    # Flatten arrays (e.g., pre_check_detail.symptoms) need EditableListWrapper
    # too — detect early so the import is included alongside the standard
    # list-child case.
    _flatten_has_array_upsert = any(
        f.get('is_array')
        for fr in ctx.get('flatten_rels', [])
        if not fr.get('is_m2o')
        for f in fr.get('fields', [])
    )
    has_list_ch = _flatten_has_array_upsert or any(
        c.get('output_type') == 'list' or (c.get('relationship') or {}).get('type') == 'many-to-many'
        for c in non_comment_ch
    )
    has_ordered_list_ch = any(
        c.get('output_type') == 'list' and (c.get('relationship') or {}).get('type') != 'many-to-many'
        and 'order' in (_raw_def(c['name'], schema).get('properties') or {})
        for c in non_comment_ch
    )

    # Child imports
    # (m2m targets used to also get an `import type { <Target> } from
    # '@/lib/<target>/types'` here, but that type is never referenced anywhere
    # in the rendered FormUpsert body — the m2m JSX only reads `item.id` /
    # `item.name` inline, with no type annotation. Always-dead import, removed
    # outright rather than gated (cmd_529).)
    child_imports_parts = []
    if has_list_ch:
        child_imports_parts.append("import EditableListWrapper, { EditableListWrapperItem } from '@/components/_standard/EditableListWrapper';")
    if has_ordered_list_ch:
        child_imports_parts.append("import OrderedEditableListWrapper from '@/components/_standard/OrderedEditableListWrapper';")
    has_grid_ch = any(
        c.get('output_type') != 'list' and (c.get('relationship') or {}).get('type') != 'many-to-many'
        for c in non_comment_ch
    )
    if has_grid_ch:
        child_imports_parts.append("import type { GridRowsProp } from '@/components/ui/data';")
        # Each grid child renders OrderedFieldsDataGrid iff it has its own
        # 'order' prop, else plain FieldsDataGrid (see the `has_order` switch
        # below) — importing both unconditionally left one dead whenever every
        # grid child fell on the same side (cmd_529, e.g. dashboard's single
        # ordered grid child left FieldsDataGrid unused).
        _grid_ch = [
            c for c in non_comment_ch
            if c.get('output_type') != 'list' and (c.get('relationship') or {}).get('type') != 'many-to-many'
        ]
        _grid_ch_has_order = [
            'order' in (_raw_def(c['name'], schema).get('properties') or {})
            for c in _grid_ch
        ]
        dg_import_parts = []
        _plain_grid_has_order = [
            has_o for c, has_o in zip(_grid_ch, _grid_ch_has_order)
            if c['property_name'] not in custom_grid_props
        ]
        if not all(_plain_grid_has_order):
            dg_import_parts.append("import FieldsDataGrid from '@/components/_standard/FieldsDataGrid';")
        if any(_plain_grid_has_order):
            dg_import_parts.append("import OrderedFieldsDataGrid from '@/components/_standard/OrderedFieldsDataGrid';")
        if dg_import_parts:
            child_imports_parts.append('\n'.join(dg_import_parts))
    if col_fn_names:
        child_imports_parts.append(f"import {{ {', '.join(col_fn_names)} }} from '../{parent}/column_def';")
    if has_indep_list_children:
        child_imports_parts.append("import ListWrapper from '@/components/_standard/ListWrapper';")
    if has_readonly_indep_grid_ch:
        child_imports_parts.append("import FieldsViewGrid from '@/components/_standard/FieldsViewGrid';")
    child_imports = '\n'.join(child_imports_parts)

    # Child variables (useRef)
    child_variables = '\n'.join(
        f"  const {safe_var_name(c['property_name'])}Ref = useRef<"
        + ("{ getItems: () => EditableListWrapperItem[] }"
           if c.get('output_type') == 'list' or (c.get('relationship') or {}).get('type') == 'many-to-many'
           else "{ getFields: () => GridRowsProp }")
        + ">(null);"
        for c in non_comment_ch
    )

    # Child grid setup (per child: column var, initial state, createNew)
    child_grid_setup_parts = []
    for c in non_comment_ch:
        child_name = c['name']
        prop_name  = c['property_name']
        child_var  = safe_var_name(prop_name)
        child_pascal = to_pascal_case(prop_name)
        child_def  = _raw_def(child_name, schema)
        child_props_dict = child_def.get('properties', {})
        is_m2m     = (c.get('relationship') or {}).get('type') == 'many-to-many'
        is_list    = c.get('output_type') == 'list'
        is_self    = child_name == model

        if c.get('use_connect') and is_list:
            # Derive label_field: m2m uses x-relationships labelField, self-ref uses own rel, else 'name'
            _rel = c.get('relationship') or {}
            if _rel.get('type') == 'many-to-many':
                _uc_label = _rel.get('label_field', 'name')
                _uc_target = _rel.get('target', child_name)
            elif child_name == model:
                _sr = next((r for r in ctx.get('parent_rels_raw', []) if r['target'] == model), None)
                _uc_label = _sr.get('label_field', 'name') if _sr else 'name'
                _uc_target = model
            else:
                _uc_label = 'name'
                _uc_target = child_name
            # Build the label expression via the shared helper so list/dotted-
            # path/array forms of labelField all work uniformly.
            built = build_label_expression('f', _uc_label, _uc_target, schema)
            if built['has_format']:
                uses_format_label_value = True
            _label_expr = built['expression']
            child_grid_setup_parts.append(
                f"  const [localInitial{child_pascal}] = useState<EditableListWrapperItem[]>(() => src.{prop_name}.map(f => ({{\n"
                f"    id: f.id || `temp-${{Date.now()}}-${{Math.random()}}`,\n"
                f"    value: f.id,\n"
                f"    label: {_label_expr},\n"
                + record_href_line(_uc_target, schema, 'f', '    ')
                + f"    originalId: f.id,\n"
                f"  }})));"
            )
            continue

        if is_list:
            ft = c.get('file_type')
            has_order = 'order' in child_props_dict
            order_line = '\n    order: f.order,' if has_order else ''
            if ft:
                child_grid_setup_parts.append(
                    f"  const [localInitial{child_pascal}] = useState<EditableListWrapperItem[]>(() => src.{prop_name}.map(f => ({{\n"
                    f"    id: f.id || `temp-${{Date.now()}}-${{Math.random()}}`,\n"
                    f"    value: f.path,\n"
                    f"    label: f.name,\n"
                    f"    originalId: f.id,{order_line}\n"
                    f"  }})));"
                )
            else:
                _list_rel = c.get('relationship') or {}
                _list_lf = _list_rel.get('label_field', 'name')
                _list_target = _list_rel.get('target', child_name)
                _list_built = build_label_expression('f', _list_lf, _list_target, schema)
                if _list_built['has_format']:
                    uses_format_label_value = True
                _list_expr = _list_built['expression']
                child_grid_setup_parts.append(
                    f"  const [localInitial{child_pascal}] = useState<EditableListWrapperItem[]>(() => src.{prop_name}.map(f => ({{\n"
                    f"    id: f.id || `temp-${{Date.now()}}-${{Math.random()}}`,\n"
                    f"    value: {_list_expr},\n"
                    f"    label: {_list_expr},\n"
                    + record_href_line(_list_target, schema, 'f', '    ')
                    + f"    originalId: f.id,{order_line}\n"
                    f"  }})));"
                )
            continue

        # Grid child — exclude only the actual parent FK column(s), found via x-relationship
        # annotations (not all FKs targeting the parent, e.g. reference_id → db_table stays).
        parent_fk_props_child = resolve_parent_fk_props(c, child_def, model)
        # x-exclusive-parents columns are not grid columns, so they take no Config argument either.
        child_rels = [r for r in get_parent_relationships(child_def)
                      if r['prop_name'] not in parent_fk_props_child
                      and r['prop_name'] not in (c.get('exclusive_parent_fks') or ())]
        rel_opt_args = ', '.join(f'{to_camel_case(r["prop_name"])}Config' for r in child_rels)
        rel_args_str = f', {rel_opt_args}' if rel_opt_args else ''

        exclude_in_create = parent_fk_props_child | {'id', 'created_at', 'updated_at', 'creator_id'}
        create_props = [k for k in child_props_dict if k not in exclude_in_create]

        def _new_prop_val(p, defn):
            actual = _get_actual_type(defn)
            fmt    = defn.get('format')
            nullable = _is_nullable(defn)
            if defn.get('_prisma_json_type'):
                # Prisma Json column: the schema default as a JSON literal
                # (`@default("[]")` -> `[]`). Prisma refuses a plain `null` for a
                # Json column, so a column without a default starts as `null`
                # only when it is nullable (Issue #907).
                if 'default' in defn:
                    return json.dumps(defn['default'])
                return 'null' if nullable else '{}'
            if actual == 'boolean':
                return str(defn.get('default', False)).lower()
            if actual == 'string' and fmt in ('date', 'date-time', 'time'):
                # A nullable date/time column starts empty, like a nullable
                # number, decimal or enum; a required one starts with a value.
                if nullable:
                    return 'null'
                return "dayjs().toISOString()"
            if actual == 'string' and defn.get('_prisma_decimal_type'):
                # Decimal-backed field: a plain quoted decimal string (never a
                # JS number literal) -- picked to be exact in binary float
                # too (10.50 has no float representation error at this
                # magnitude), but the point is the *type*: this seed must
                # stay a string all the way to the Prisma create() call, the
                # same as any real Decimal write.
                if 'default' in defn:
                    return f"'{defn['default']}'"
                if nullable:
                    return 'null'
                return "'10.50'"
            if actual == 'string':
                # Prisma nativeEnum-backed field: '' is not a valid enum member,
                # so the new-row seed must use the schema's actual default
                # (mirrors build_context.py:_default_value, cmd_446 pilot).
                if defn.get('_prisma_native_enum_type') and 'default' in defn:
                    return f"'{defn['default']}'"
                if defn.get('_prisma_native_enum_type') and nullable:
                    # Nullable (e.g. stack_mode/group_by_bucket) with no schema
                    # default — seeding with enum[0] would fabricate meaning
                    # that was never chosen, so leave it unset instead.
                    return 'null'
                if defn.get('_prisma_native_enum_type') and isinstance(defn.get('enum'), list) and defn['enum']:
                    # Required field with no schema default — a required
                    # column can't be left empty, so fall back to the first
                    # declared enum member so create() still receives a valid
                    # enum value.
                    return f"'{defn['enum'][0]}'"
                if isinstance(defn.get('enum'), list) and defn['enum']:
                    # Plain (non-nativeEnum) string-enum field -- same gap as
                    # the nativeEnum branches above, mirrors
                    # build_context.py:_default_value's parallel branch
                    # (cmd_594). Unlike the nativeEnum branch, this one had
                    # no nullable check at all: an untouched optional field
                    # (e.g. sales_order_line.cancellation_reason) was always
                    # seeded with the first enum member, fabricating a
                    # choice nobody made (cmd_1010).
                    if 'default' in defn:
                        return f"'{defn['default']}'"
                    if nullable:
                        return "''"
                    return f"'{defn['enum'][0]}'"
                if 'default' in defn:
                    # Plain (non-enum) string field with a Prisma
                    # `@default(...)`: seed the writable default instead of
                    # '' so an untouched new-row doesn't silently overwrite
                    # it on create (cmd_594).
                    return f"'{defn['default']}'"
                return "''"
            if actual in ('integer', 'number'):
                if nullable:
                    return 'null'
                schema_default = defn.get('default')
                if schema_default is None:
                    return '0'
                # Integer-enum defaults may be string labels (e.g. 'outstanding');
                # emit the stored ordinal so the row value typechecks as a number.
                return _enum_value_literal(defn, schema_default)
            return 'null'

        create_body = '\n'.join(
            f"    {p}: {_new_prop_val(p, child_props_dict[p])},"
            for p in create_props
        )

        parent_fk_assignments = '\n'.join(
            f"    {fk_prop}: src.id," for fk_prop in sorted(parent_fk_props_child)
        )
        _columns_line = f"  const {child_var}Columns = use{to_pascal_case(prop_name)}Columns(true{rel_args_str});\n\n"
        child_grid_setup_parts.append(
            f"{_columns_line}"
            f"  const [localInitial{child_pascal}] = useState<GridRowsProp>(() => src.{prop_name}.map(f => ({{ ...f, id: f.id || `temp-${{Date.now()}}-${{Math.random()}}` }})));\n\n"
            f"  const createNew{child_pascal} = () => ({{\n"
            f"    id: `temp-${{Date.now()}}-${{Math.random()}}`,\n"
            f"{create_body}\n"
            f"{parent_fk_assignments}\n"
            f"  }});"
        )

    # Column-hook calls for independent grid-style children (read-only from the
    # parent, cmd_1047 "Otsu" ruling) -- called unconditionally at the top level
    # like every other column-hook call above (React hooks rules), with NO
    # EntityAutocompleteCellConfig args: use{Prop}Columns(false) alone already
    # renders every column non-editable and every FK column via its labelField
    # (column_def_context's ternary falls to the read-only branch whenever no
    # {prop}Config is passed in) -- exactly what FormView.tsx's own read-only
    # grid already does for these same children. The JSX that references
    # {child_var}Columns is built below into indep_list_readonly_jsx.
    for c in readonly_indep_grid_ch:
        prop_name = c['property_name']
        child_var = safe_var_name(prop_name)
        child_grid_setup_parts.append(
            f"  const {child_var}Columns = use{to_pascal_case(prop_name)}Columns(false);"
        )

    child_grid_setup = '\n'.join(child_grid_setup_parts)

    # For each child grid m2o relation, build an EntityAutocompleteCellConfig.
    # The label-lookup map is seeded from src.{child}.{relation} (the FK-included rows
    # already on screen) and from initial{Target}s (the limited initial fetch).
    #
    # Exclusion set here must match the one used to build child_rels/rel_args_str
    # above (parent_fk_props_cdef only) -- these EntityAutocompleteCellConfig
    # declarations are exactly what child_rels' useMemo hook names reference.
    # A parent-level relation of the same prop_name is NOT interchangeable: since
    # commit b9afc7be the parent level uses a different variable shape
    # ({prop}SearchAction/{prop}CurrentOption) than the child grid's
    # EntityAutocompleteCellConfig, so excluding on parent_rel_prop_names here
    # (as before b9afc7be) silently dropped the child's own declaration whenever
    # the parent happened to have a same-named relation (e.g. organization_id),
    # leaving child_rels' call site reference a useMemo that was never declared.
    processed_rels: set[str] = set()
    child_entity_rel_opt = []
    for c in non_comment_ch:
        if c.get('output_type') == 'list' or (c.get('relationship') or {}).get('type') == 'many-to-many':
            continue
        # A grid replaced by a hand-written component (custom_grid_props) still gets its
        # column definitions, built with these configs and handed to the component as
        # `columns`, so its configs are declared too (Issue #1466).
        cdef = _raw_def(c['name'], schema)
        parent_fk_props_cdef = resolve_parent_fk_props(c, cdef, model) | set(c.get('exclusive_parent_fks') or ())
        child_prop_name = c['property_name']
        for r in get_parent_relationships(cdef):
            if r['prop_name'] in parent_fk_props_cdef:
                continue
            if r['prop_name'] in processed_rels:
                continue
            processed_rels.add(r['prop_name'])

            prop_camel    = to_camel_case(r['prop_name'])
            target        = r['target']
            target_pascal = to_pascal_case(target)
            label_field   = r.get('label_field', 'name')
            label_base    = r['prop_name'].removesuffix('_id') if r['prop_name'].endswith('_id') else r['prop_name']
            label_camel   = to_camel_case(label_base)
            config_var    = f'{prop_camel}Config'
            lookup_var    = f'{prop_camel}Lookup'
            initial_opts_var = f'{prop_camel}InitialOpts'
            prop_initial  = f'initial{target_pascal}s'
            prop_search   = f'search{target_pascal}Options'

            # label_field may be a single field name or a composite path list
            # (e.g. ['product.name', 'location', 'lot_number']) — always go
            # through build_label_expression rather than raw `item.{label_field}`
            # property access, which breaks on composite/array labelField.
            item_built = build_label_expression('item', label_field, target, schema)
            row_built  = build_label_expression(f'row.{label_base}', label_field, target, schema)
            if item_built['has_format'] or row_built['has_format']:
                uses_format_label_value = True

            child_entity_rel_opt.append(
                f"  const {lookup_var} = useMemo<Map<string, string>>(() => {{\n"
                f"    const m = new Map<string, string>();\n"
                f"    src.{child_prop_name}.forEach(row => {{\n"
                f"      if (row.{label_base}) m.set(row.{label_base}.id, {row_built['expression']});\n"
                f"    }});\n"
                f"    ({prop_initial} ?? []).forEach(item => {{ m.set(item.id, {item_built['expression']}); }});\n"
                f"    return m;\n"
                f"  }}, [src.{child_prop_name}, {prop_initial}]);\n"
                f"  const {initial_opts_var} = useMemo(() =>\n"
                f"    ({prop_initial} ?? []).map(item => ({{ id: item.id, label: {item_built['expression']} }})),\n"
                f"  [{prop_initial}]);\n"
                f"  const {config_var} = useMemo<EntityAutocompleteCellConfig>(() => ({{\n"
                f"    searchAction: async (query, includeIds) => {{\n"
                f"      const rows = (await {prop_search}?.(query, includeIds)) ?? [];\n"
                f"      rows.forEach(item => {{ {lookup_var}.set(item.id, {item_built['expression']}); }});\n"
                f"      return rows.map(item => ({{ id: item.id, label: {item_built['expression']} }}));\n"
                f"    }},\n"
                f"    initialOptions: {initial_opts_var},\n"
                f"    labelLookup: {lookup_var},\n"
                f"    label: tf('{label_camel}'),\n"
                f"  }}), [{initial_opts_var}, {prop_search}, {lookup_var}, tf]);"
            )
    child_entity_rel_option_setups = '\n'.join(child_entity_rel_opt)

    # Child form data handling
    child_fdh_parts = []
    for c in non_comment_ch:
        child_name = c['name']
        prop_name  = c['property_name']
        child_var  = safe_var_name(prop_name)
        form_key   = singularize(prop_name)
        child_def  = _raw_def(child_name, schema)
        child_props_dict = child_def.get('properties', {})
        is_m2m = (c.get('relationship') or {}).get('type') == 'many-to-many'
        is_list = c.get('output_type') == 'list'
        is_self = child_name == model

        if c.get('use_connect') and is_list:
            item_var = singularize(child_var)
            child_fdh_parts.append(
                f"    const {child_var} = {child_var}Ref.current?.getItems?.() || [];\n\n"
                f"    {child_var}.forEach((item) => {{\n"
                f"      const itemId =\n"
                f"        item.originalId ??\n"
                f"        (typeof item.value === 'string' || typeof item.value === 'number' ? item.value : undefined);\n"
                f"      formData.append(\n"
                f"        '{form_key}[]',\n"
                f"        JSON.stringify({{\n"
                f"          id: itemId,\n"
                f"          name: item.label ?? item.value,\n"
                f"        }})\n"
                f"      );\n"
                f"    }});"
            )
            continue

        if is_list:
            ft = c.get('file_type')
            has_order = 'order' in child_props_dict
            order_prop = '\n          order: item.order,' if has_order else ''
            if ft:
                child_fdh_parts.append(
                    f"    const {child_var} = {child_var}Ref.current?.getItems?.() || [];\n\n"
                    f"    {child_var}.forEach((item) => {{\n"
                    f"      const itemId = item.originalId || (typeof item.id === 'string' && item.id.startsWith('temp-') ? undefined : item.id);\n"
                    f"      formData.append(\n"
                    f"        '{form_key}[]',\n"
                    f"        JSON.stringify({{\n"
                    f"          id: itemId,{order_prop}\n"
                    f"          name: item.label,\n"
                    f"          path: item.value,\n"
                    f"        }})\n"
                    f"      );\n"
                    f"    }});"
                )
            else:
                child_fdh_parts.append(
                    f"    const {child_var} = {child_var}Ref.current?.getItems?.() || [];\n\n"
                    f"    {child_var}.forEach((item) => {{\n"
                    f"      const itemId = item.originalId || (typeof item.id === 'string' && item.id.startsWith('temp-') ? undefined : item.id);\n"
                    f"      formData.append(\n"
                    f"        '{form_key}[]',\n"
                    f"        JSON.stringify({{\n"
                    f"          id: itemId,{order_prop}\n"
                    f"          name: item.value,\n"
                    f"        }})\n"
                    f"      );\n"
                    f"    }});"
                )
            continue

        # Grid child
        parent_fk_props_ser = resolve_parent_fk_props(c, child_def, model)
        exclude_ser = parent_fk_props_ser | {'id', 'created_at', 'updated_at', 'creator_id'}
        ser_props = [k for k in child_props_dict if k not in exclude_ser]
        serialize = '\n'.join(f"          {p}: field.{p}," for p in ser_props)
        child_fdh_parts.append(
            f"    const {child_var} = {child_var}Ref.current?.getFields?.() || [];\n\n"
            f"    ({child_var} as GridRowsProp).forEach((field) => {{\n"
            f"      formData.append(\n"
            f"        '{form_key}[]',\n"
            f"        JSON.stringify({{\n"
            f"          id: field.id.startsWith('temp-') ? undefined : field.id,\n"
            f"{serialize}\n"
            f"        }})\n"
            f"      );\n"
            f"    }});"
        )
    child_form_data_handling = '\n'.join(child_fdh_parts)

    # Child datagrid required-field validation (injected at start of handleSubmit)
    child_validation_parts = []
    exclude_validation = {'id', 'created_at', 'updated_at', 'creator_id', 'order', 'approvable_id'}
    for c in non_comment_ch:
        child_name = c['name']
        prop_name  = c['property_name']
        child_var  = safe_var_name(prop_name)
        child_pascal = to_pascal_case(prop_name)
        child_title_label = ' '.join(w.capitalize() for w in prop_name.split('_'))
        child_def  = _raw_def(child_name, schema)
        child_props_dict_v = child_def.get('properties', {})
        is_list = c.get('output_type') == 'list'
        is_m2m  = (c.get('relationship') or {}).get('type') == 'many-to-many'

        if is_list or is_m2m or c.get('file_type') or c.get('use_connect'):
            continue

        # Required fields excluding the parent FK and audit columns; booleans always have a value
        child_required_all = child_def.get('required', [])
        parent_fk_props_val = resolve_parent_fk_props(c, child_def, model)
        required_validatable = [
            k for k in child_required_all
            if k not in exclude_validation
            and k not in parent_fk_props_val
            and _get_actual_type(child_props_dict_v.get(k, {})) != 'boolean'
        ]

        if not required_validatable:
            continue

        req_props_js = ', '.join(f"'{p}'" for p in required_validatable)
        child_validation_parts.append(
            f"    const invalid{child_pascal} = ({child_var}Ref.current?.getFields?.() || []).filter((row: Record<string, unknown>) =>\n"
            f"      [{req_props_js}].some((prop: string) => row[prop] == null || row[prop] === '')\n"
            f"    );\n"
            f"    if (invalid{child_pascal}.length > 0) {{\n"
            f"      setError('{child_title_label}: required fields ({', '.join(required_validatable)}) must be filled for all rows.');\n"
            f"      return;\n"
            f"    }}"
        )
    child_validation_code = '\n\n'.join(child_validation_parts)

    # Child grid components (JSX)
    child_grid_components_parts = []
    for c in non_comment_ch:
        child_name  = c['name']
        prop_name   = c['property_name']
        child_var   = safe_var_name(prop_name)
        child_pascal = to_pascal_case(prop_name)
        child_camel  = to_camel_case(prop_name)
        child_title_label = ' '.join(w.capitalize() for w in prop_name.split('_'))
        child_def    = _raw_def(child_name, schema)
        child_props_dict = child_def.get('properties', {})
        is_m2m = (c.get('relationship') or {}).get('type') == 'many-to-many'
        is_list = c.get('output_type') == 'list'
        is_self = child_name == model
        rel = c.get('relationship') or {}

        if c.get('use_connect') and is_list:
            if is_m2m:
                autocomplete_target = rel['target']
                # label_field for m2m comes from x-relationships labelField config
                ac_label_field = rel.get('label_field', 'name')
            elif is_self:
                autocomplete_target = model
                # self-referential: use the self-relationship's label_field
                self_rel_info = next((r for r in parent_rels_raw if r['target'] == model), None)
                ac_label_field = self_rel_info.get('label_field', 'name') if self_rel_info else 'name'
            else:  # optional FK list
                autocomplete_target = child_name
                # for optional-FK lists, look for a labelField in the child's x-relationship back to this entity,
                # otherwise fall back to 'name'
                ac_label_field = 'name'
            target_pascal = to_pascal_case(autocomplete_target)
            self_rel = next((r for r in parent_rels_raw if r['target'] == model), None) if is_self else None
            filter_logic = f'.filter(item => !item.{self_rel["prop_name"]} || item.{self_rel["prop_name"]} === src.id)' if self_rel else ''
            ac_built = build_label_expression('item', ac_label_field, autocomplete_target, schema)
            if ac_built['has_format']:
                uses_format_label_value = True
            ac_label_expr = ac_built['expression']
            # Server-search variant: pass initialAutocompleteOptions (limited initial set
            # mapped to {id, label}) and a wrapped searchOptions action. Self-referential
            # filtering (avoid picking your own row) is preserved on top of the server
            # results client-side via excludeOptionIds.
            search_action_var = f'search{target_pascal}Options'
            initial_data_var  = f'initial{target_pascal}s'
            # Self-referential searches (target === this entity) pass the record
            # being edited through as `context.formValues` — the only case where
            # "narrow candidates by a sibling field on the current record" is
            # semantically meaningful, since source and candidate share the same
            # shape. Every other entity's autocomplete_filter.ts stub still
            # defaults to a no-op {} regardless, so this is inert unless a
            # hand-written filter (see lib/{{ entity }}/autocomplete_filter.ts)
            # opts in.
            #
            # cmd_652: `src` is the initial DB snapshot passed in as a prop —
            # it does NOT reflect an in-progress edit made earlier in the
            # same form session (e.g. changing a sibling field before
            # picking a self-ref candidate). Every field with a live
            # useState variable (live_state_var_by_field) is overridden on
            # top of the src spread with its CURRENT on-screen value; fields
            # without a live var (e.g. uncontrolled text inputs) still come
            # from src unchanged. This is unconditional and generic — the
            # generator does not decide which field (if any) matters, it
            # just makes every live value visible; a hand-written filter
            # (lib/{{ entity }}/autocomplete_filter.ts) picks whichever
            # field its own business rule needs from context.formValues.
            _live_override_str = ', '.join(
                f"{_f}: {_v}" for _f, _v in live_state_var_by_field.items()
            )
            _search_call_args = 'query, includeIds'
            if is_self:
                _formvalues_expr = (
                    "{ ...(src as unknown as Record<string, unknown>)"
                    + (f", {_live_override_str}" if _live_override_str else "")
                    + " }"
                )
                _search_call_args = (
                    "query, includeIds, undefined, "
                    f"{{ callerEntity: '{model}', formValues: {_formvalues_expr} }}"
                )
            elif not is_m2m:
                # Optional-FK list child: the picker offers only records that
                # are not attached to a parent yet. The target names its
                # caller through `callerEntity` to select that narrowing.
                _search_call_args = f"query, includeIds, undefined, {{ callerEntity: '{parent}' }}"
            _ch_prop_def = model_def.get('properties', {}).get(prop_name, {})
            _ch_width_cols = _ui_width_cols(_ch_prop_def)
            if _ch_width_cols:
                has_box_import = True
            _ch_m2m_jsx = (
                f"      <EditableListWrapper\n"
                f"        ref={{{child_var}Ref}}\n"
                f"        initialItems={{localInitial{child_pascal}}}\n"
                f"        itemType=\"autocomplete\"\n"
                f"        addButtonLabel=\"Add {child_title_label}\"\n"
                f"        showTitle={{true}}\n"
                f"        title={{tf('{child_camel}')}}\n"
                f"        textFieldLabel=\"Name\"\n"
                f"        textFieldPlaceholder=\"Enter name\"\n"
                f"        searchOptions={{async (query, includeIds) => {{\n"
                f"          const rows = (await {search_action_var}?.({_search_call_args})) ?? [];\n"
                f"          return rows{filter_logic}.map(item => ({{ id: item.id, label: {ac_label_expr} }}));\n"
                f"        }}}}\n"
                f"        initialAutocompleteOptions={{({initial_data_var} ?? []){filter_logic}.map(item => ({{\n"
                f"          id: item.id,\n"
                f"          label: {ac_label_expr},\n"
                f"        }}))}}\n"
                f"        excludeOptionIds={{[src.id]}}\n"
                f"      />"
            )
            child_grid_components_parts.append(_maybe_box_wrap(_ch_m2m_jsx, _ch_width_cols))
            continue

        if is_list:
            ft = c.get('file_type')
            has_order = 'order' in child_props_dict
            list_comp = 'OrderedEditableListWrapper' if has_order else 'EditableListWrapper'
            _ch_prop_def = model_def.get('properties', {}).get(prop_name, {})
            _ch_width_cols = _ui_width_cols(_ch_prop_def)
            if _ch_width_cols:
                has_box_import = True
            if ft:
                accepted = ('image/jpeg,image/png,image/gif,image/webp' if ft == 'image'
                            else '.pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.zip')
                _ch_list_jsx = (
                    f"      <{list_comp}\n"
                    f"        ref={{{child_var}Ref}}\n"
                    f"        initialItems={{localInitial{child_pascal}}}\n"
                    f"        itemType=\"file\"\n"
                    f"        fileVariant=\"{ft}\"\n"
                    f"        acceptedFileTypes=\"{accepted}\"\n"
                    f"        addButtonLabel=\"Add {child_title_label}\"\n"
                    f"        showTitle={{true}}\n"
                    f"        title={{tf('{child_camel}')}}\n"
                    f"      />"
                )
            else:
                _ch_list_jsx = (
                    f"      <{list_comp}\n"
                    f"        ref={{{child_var}Ref}}\n"
                    f"        initialItems={{localInitial{child_pascal}}}\n"
                    f"        itemType=\"text\"\n"
                    f"        addButtonLabel=\"Add {child_title_label}\"\n"
                    f"        showTitle={{true}}\n"
                    f"        title={{tf('{child_camel}')}}\n"
                    f"        textFieldLabel=\"Name\"\n"
                    f"        textFieldPlaceholder=\"Enter name\"\n"
                    f"      />"
                )
            child_grid_components_parts.append(_maybe_box_wrap(_ch_list_jsx, _ch_width_cols))
            continue

        # Grid child
        if prop_name in custom_grid_props:
            child_grid_components_parts.append(
                f"      <{child_pascal}\n"
                f"        ref={{{child_var}Ref}}\n"
                f"        initialFields={{localInitial{child_pascal}}}\n"
                f"        createNewRow={{createNew{child_pascal}}}\n"
                f"        columns={{{child_var}Columns}}\n"
                f"        title={{tf('{child_camel}')}}\n"
                f"      />"
            )
            continue
        has_order = 'order' in child_props_dict
        grid_comp = 'OrderedFieldsDataGrid' if has_order else 'FieldsDataGrid'
        child_grid_components_parts.append(
            f"      <{grid_comp}\n"
            f"        ref={{{child_var}Ref}}\n"
            f"        initialFields={{localInitial{child_pascal}}}\n"
            f"        columns={{{child_var}Columns}}\n"
            f"        createNewRow={{createNew{child_pascal}}}\n"
            f"        addButtonLabel=\"Add {child_title_label}\"\n"
            f"        deleteDialogTitle=\"Delete Selected {child_title_label}?\"\n"
            f"        deleteDialogMessage=\"Are you sure you want to delete the selected item(s)? This action cannot be undone.\"\n"
            f"        showTitle={{true}}\n"
            f"        title={{tf('{child_camel}')}}\n"
            f"      />"
        )

    child_grid_components = '\n'.join(child_grid_components_parts)

    # Read-only JSX for independent mandatory-FK list children (isEdit-guarded, no add/delete)
    indep_list_readonly_parts = []
    for c in indep_list_ch:
        prop = c['property_name']
        child_camel = to_camel_case(prop)
        ft = c.get('file_type')
        rel = c.get('relationship') or {}
        _indep_prop_def = model_def.get('properties', {}).get(prop, {})
        _indep_width_cols = _ui_width_cols(_indep_prop_def)
        if _indep_width_cols:
            has_box_import = True
        if ft:
            _indep_jsx = (
                f"      {{isEdit && (\n"
                f"        <ListWrapper\n"
                f"          items={{src.{prop}.map(f => ({{\n"
                f"            id: f.id,\n"
                f"            value: f.path,\n"
                f"            label: f.name,\n"
                f"          }}))}}\n"
                f"          itemType=\"file\"\n"
                f"          fileVariant=\"{ft}\"\n"
                f"          showTitle={{true}}\n"
                f"          title={{tf('{child_camel}')}}\n"
                f"        />\n"
                f"      )}}"
            )
        else:
            _lf = rel.get('label_field', 'name')
            _target = rel.get('target', c.get('name', ''))
            _built = build_label_expression('f', _lf, _target, schema)
            _view_val = _built['expression']
            if _built['has_format']:
                uses_format_label_value = True
            _indep_jsx = (
                f"      {{isEdit && (\n"
                f"        <ListWrapper\n"
                f"          items={{src.{prop}.map(f => ({{\n"
                f"            id: f.id,\n"
                f"            value: {_view_val},\n"
                f"            label: {_view_val},\n"
                + record_href_line(_target, schema, 'f', '            ')
                + f"          }}))}}\n"
                f"          itemType=\"text\"\n"
                f"          showTitle={{true}}\n"
                f"          title={{tf('{child_camel}')}}\n"
                f"        />\n"
                f"      )}}"
            )
        indep_list_readonly_parts.append(_maybe_box_wrap(_indep_jsx, _indep_width_cols))

    # Read-only JSX for independent grid-style children (own x-generate,
    # output_type != 'list') -- reuses FieldsViewGrid + use{Prop}Columns(false),
    # the exact same read-only rendering FormView.tsx already uses for these
    # children (see form_view_context's grid_children/column_variables above),
    # rather than the editable DataGridClient/EntityAutocompleteCellConfig path
    # child_grid_setup/child_entity_rel_opt build for a WRITABLE grid child.
    for c in readonly_indep_grid_ch:
        prop = c['property_name']
        child_camel = to_camel_case(prop)
        child_var = safe_var_name(prop)
        _ro_prop_def = model_def.get('properties', {}).get(prop, {})
        _ro_width_cols = _ui_width_cols(_ro_prop_def)
        if _ro_width_cols:
            has_box_import = True
        _ro_jsx = (
            f"      {{isEdit && (\n"
            f"        <div>\n"
            f"          <h2>{{tf('{child_camel}')}}</h2>\n"
            f"          <FieldsViewGrid fields={{src.{prop}}} columns={{{child_var}Columns}} />\n"
            f"        </div>\n"
            f"      )}}"
        )
        indep_list_readonly_parts.append(_maybe_box_wrap(_ro_jsx, _ro_width_cols))

    indep_list_readonly_jsx = '\n'.join(indep_list_readonly_parts)

    # FormUpsert params signature.
    # Each selection target / selector OTO target now contributes:
    #   - initial{Xxx}s   : Xxx[] (limited initial set fetched server-side)
    #   - search{Xxx}Options : (query, includeIds) => Promise<Xxx[]>
    # The page server-fetches both and passes them as props.
    # selection_targets (ctx-level, built in build_context.py's
    # _get_selection_targets()) is computed from the UNFILTERED
    # parent_rels_raw, so a target reachable *only* through a readonly FK
    # (e.g. x-splittable's self-referencing parent_{{model}}_id, excluded
    # above from the editable parent_rels_raw/selector_oto_rels) still ends
    # up here — the resulting initial{Xxx}s/search{Xxx}Options props are
    # then never referenced by the (correctly readonly-excluding) field JSX
    # below, leaving them unused (lint finding). Drop a target only
    # when every many-to-one relation naming it is readonly and no
    # surviving (non-readonly) parent_rels_raw/selector_oto_rels entry
    # reaches it either — i.e. it has no other, still-editable path in.
    _readonly_rel_targets = {rel['target'] for _pn, rel in rel_by_prop.items() if _pn in readonly_field_names}
    _editable_rel_targets = {r['target'] for r in parent_rels_raw} | {r['target'] for r in selector_oto_rels}
    _readonly_only_targets = _readonly_rel_targets - _editable_rel_targets
    # cmd_1007: same reasoning as _readonly_only_targets just above, applied
    # to x-display.form exclusion instead of readonly status -- a target
    # reachable only through an editable-but-undisplayed parent_rels_raw/
    # selector_oto_rels entry also has no live path in (rel_opt_setups for
    # that relation is skipped above), so its initial{Xxx}s/
    # search{Xxx}Options/PermissionDenied props would otherwise go unused
    # the same way a readonly-only target's did (goods_receipt_line's
    # inventory_id -> target inventory).
    _displayed_editable_rel_targets = (
        {r['target'] for r in parent_rels_raw if _displayed(r['prop_name'])}
        | {r['target'] for r in selector_oto_rels if _displayed(r['prop_name'])}
    )
    _undisplayed_only_targets = (
        _editable_rel_targets - _displayed_editable_rel_targets - _readonly_only_targets
    )
    # cmd_1047i: same reasoning again, applied to a read-only independent grid
    # child (cmd_1047 "Otsu" -- own x-generate, embedded read-only via
    # FieldsViewGrid straight from src.<prop>, no per-column
    # EntityAutocompleteCellConfig wiring at all). _get_selection_targets()
    # (build_context.py) walks EVERY non-list/non-comment/non-m2m child's own
    # many-to-one relations to build child_entity_rel_targets, with no
    # awareness of PR#530's is_independent/write_ch narrowing -- a target
    # reachable only through such a child's own FK field (e.g.
    # goods_receipt_line's destination_bin_id -> bin, purchase_order_line_id
    # -> purchase_order_line, asn_line_id -> asn_line, item_id -> item,
    # inventory_id -> inventory) has no live initial{Xxx}s/search{Xxx}Options
    # consumer either, since FieldsViewGrid reads the labelField value
    # already embedded in src, not a separate autocomplete prop.
    _indep_grid_child_rel_targets: set[str] = set()
    for _c in readonly_indep_grid_ch:
        _c_def = _raw_def(_c['name'], schema)
        _c_parent_fk_props = resolve_parent_fk_props(_c, _c_def, model) | set(_c.get('exclusive_parent_fks') or ())
        _indep_grid_child_rel_targets |= {
            r['target']
            for r in get_parent_relationships(_c_def)
            if r['prop_name'] not in _c_parent_fk_props
            and r['target'] != _c['name']
        }
    # A target an editable inline grid child's own FK also needs (its
    # EntityAutocompleteCellConfig, see child_entity_rel_opt below) is NOT
    # indep-grid-only: dropping its initial{Xxx}s/search{Xxx}Options props
    # because a read-only independent child shares it leaves the editable
    # child's config referencing props the form never declared.
    _editable_child_rel_targets: set[str] = set()
    for _ec in non_comment_ch:
        if _ec.get('output_type') == 'list' or (_ec.get('relationship') or {}).get('type') == 'many-to-many':
            continue
        _ec_def = _raw_def(_ec['name'], schema)
        _ec_parent_fk_props = resolve_parent_fk_props(_ec, _ec_def, model) | set(_ec.get('exclusive_parent_fks') or ())
        _editable_child_rel_targets |= {
            r['target']
            for r in get_parent_relationships(_ec_def)
            if r['prop_name'] not in _ec_parent_fk_props
        }
    _indep_grid_only_targets = (
        _indep_grid_child_rel_targets - _editable_rel_targets - _readonly_only_targets
        - _undisplayed_only_targets - _editable_child_rel_targets
    )
    selection_targets = [
        t for t in selection_targets
        if t in _editable_child_rel_targets
        or (t not in _readonly_only_targets and t not in _undisplayed_only_targets
            and t not in _indep_grid_only_targets)
    ]
    _all_targets = list(selection_targets) + [
        r['target'] for r in selector_oto_rels if _displayed(r['prop_name'])
    ]
    # Dedupe while preserving order
    _seen: set[str] = set()
    _ordered_targets: list[str] = []
    for _t in _all_targets:
        if _t not in _seen:
            _seen.add(_t)
            _ordered_targets.append(_t)
    _initial_props = [f"initial{to_pascal_case(t)}s = []" for t in _ordered_targets]
    # ...PermissionDenied is only read inside the rel_opt_setups block below
    # (single-FK autocomplete: `const {denied_var} = Boolean(initial{Target}s
    # PermissionDenied)`, one per parent_rels_raw / selector_oto_rels entry) —
    # a target that's only a plain m2m/list child (selection_targets but not
    # also an FK relation target) never reads it, so declaring it
    # unconditionally for every selection_target left it dead for those
    # entities (cmd_529, e.g. organization's `users` child). Only declare it
    # for targets that are actually FK-relation targets.
    _fk_rel_targets = {r['target'] for r in parent_rels_raw} | {r['target'] for r in selector_oto_rels}
    _denied_props  = [
        f"initial{to_pascal_case(t)}sPermissionDenied = false"
        for t in _ordered_targets
        if t in _fk_rel_targets
    ]
    _search_props  = [f"search{to_pascal_case(t)}Options" for t in _ordered_targets]
    extra_default_props = ', '.join(_initial_props + _denied_props + _search_props)
    entity_edit_components = ctx.get('entity_edit_components') or []
    has_current_user_role_ids = bool(entity_edit_components)
    # `permissions` is read by the `canDelete` line (itself gated on
    # can_delete/can_invalidate, cmd_529), the entity_edit_components JSX
    # below, and the comment_jsx_parts block further down (every
    # has_comment_children entity's CommentListWrapper reads
    # `permissions?.update` unconditionally, regardless of mentions) — an
    # entity with none of the three leaves it dead. Still part of
    # FormUpsertProps (the caller still passes it), so alias rather than drop
    # the destructured binding. has_comment_children was missing from this
    # condition until cmd_538 (masked pre-cmd_538 because nothing type-checked
    # a has_comment_children entity's rendered FormUpsert.tsx against real
    # Prisma/FormUpsertProps types — see the mention-gate fixture's cmd_538
    # section in docs/knowledge/mention-system.md — every has_comment_children
    # entity with neither can_delete/can_invalidate/entity_edit_components
    # would have hit a "Cannot find name 'permissions'" tsc error on this
    # exact branch, mention-unrelated).
    _permissions_used = bool(can_delete) or bool(ctx.get('can_invalidate')) or has_current_user_role_ids or has_comment_children or can_save_and_continue(ctx)
    _permissions_binding = 'permissions' if _permissions_used else 'permissions: _permissions'
    if extra_default_props or has_comment_children or has_current_user_role_ids:
        form_upsert_params = (
            f"{{ src, isEdit, {_permissions_binding}"
            + (', currentUserId' if has_comment_children or has_current_user_role_ids else '')
            + (', canViewUserProfile, mentionUserContext' if comment_has_mention_fu else '')
            + (', currentUserRoleIds' if has_current_user_role_ids else '')
            + (f', {extra_default_props}' if extra_default_props else '')
            + " }: FormUpsertProps"
        )
    else:
        form_upsert_params = f"{{ src, isEdit, {_permissions_binding} }}: FormUpsertProps"

    # Validation call
    validation_entry_lines = ['    isEdit,', '    id: src.id,']
    validation_entry_lines.extend(f"    {p}: {p}Ref.current?.value || ''," for p in text_props)
    validation_entry_lines.extend(f"    {p}: {p}Ref.current?.value || ''," for p in number_props)
    validation_entry_lines.extend(f"    {p}: {p}Ref.current?.value || ''," for p in decimal_props)
    validation_entry_lines.extend(f"    {p}: {p}Ref.current?.value || ''," for p in link_uri_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in date_time_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in image_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in file_uri_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in mention_props)
    validation_entry_lines.extend(f"    {r['prop_name']}: {safe_var_name(r['prop_name'])}," for r in parent_rels_raw)
    validation_entry_lines.extend(f"    {r['prop_name']}: {safe_var_name(r['prop_name'])}," for r in selector_oto_rels)
    # Direct-attachment FK: validate against the id (not the whole state
    # object -- an object is never "missing" to _is_missing_value's None/''
    # check in validation_context.py, which would silently defeat required
    # validation for every direct-attachment field).
    validation_entry_lines.extend(
        f"    {r['prop_name']}: {safe_var_name(r['relation_name'])}?.id ?? null," for r in direct_attachment_rels
    )
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in boolean_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in enum_int_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in enum_str_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in custom_upsert_props)
    validation_entry_lines.extend(f"    {p}: {safe_var_name(p)}," for p in entity_select_props)
    val_entries = '\n'.join(validation_entry_lines)
    validation_call = f"  const getValidationError = () => validateForm({{\n{val_entries}\n  }});"

    # Comment children JSX
    comment_jsx_parts = []
    comment_add_id_expr = 'src.id'  # default: old pattern uses parent entity id
    has_reactions = bool(ctx.get('named_constants'))
    # toggle{Parent}CommentReaction's `type` param is the precise reaction-enum
    # literal union (see generators.reaction_type_ts) — narrower than the shared
    # CommentListWrapper's `string | number` callback signature. TS's strict
    # (contravariant) function-parameter checking rejects the plain function
    # reference here even though it's runtime-safe (the UI only ever forwards
    # values that already came from COMMENT_REACTION_TYPES), hence the cast.
    _reaction_props = (
        f"          reactionTypes={{[...COMMENT_REACTION_TYPES]}}\n"
        f"          onToggleReaction={{toggle{parent_pascal}CommentReaction as (commentId: string, type: string | number) => Promise<CommentReactionSummary>}}\n"
        if has_reactions else ""
    )
    # Mention support on the edit page's comment thread (cmd_538): searchUsers
    # wires MentionInput into CommentListWrapper's compose/edit textareas (the
    # candidate picker cmd_522c only ever wired onto an entity's own fields,
    # never the comment box — this closes that gap). renderMessage wires
    # MentionText into the same display cmd_522c already wired for
    # form_view.tsx.jinja2, so a comment's mentions render as links here too
    # instead of showing the raw @[user_id:<id>] marker.
    _mention_props = (
        f"          searchUsers={{(q) => searchMentionUserOptions(q, {{ entity: '{parent}', id: src.id }})}}\n"
        f"          renderMessage={{(c) => <MentionText text={{c.message}} userContext={{mentionUserContext ?? {{}}}} canViewUserProfile={{Boolean(canViewUserProfile)}} />}}\n"
        if comment_has_mention_fu else ""
    )
    for c in comment_children:
        if c.get('bridge'):
            prop = c['property_name']
            comment_add_id_expr = f'src.{prop}!.id'
            comment_jsx_parts.append(
                f"      {{isEdit && (\n"
                f"        <CommentListWrapper\n"
                f"          comments={{src.{prop}?.comments ?? []}}\n"
                f"          showTitle={{true}}\n"
                f"          title={{tf('comments')}}\n"
                f"          currentUserId={{currentUserId}}\n"
                f"          permissions={{{{ create: permissions?.update ?? false, delete: permissions?.update ?? false }}}}\n"
                f"          onCreateComment={{handleCreateComment}}\n"
                f"          onUpdateComment={{handleUpdateComment}}\n"
                f"          onDeleteComment={{handleDeleteComment}}\n"
                f"{_mention_props}"
                f"{_reaction_props}"
                f"        />\n"
                f"      )}}"
            )
        else:
            prop = c['property_name']
            child_camel = to_camel_case(prop)
            comment_jsx_parts.append(
                f"      {{isEdit && (\n"
                f"        <CommentListWrapper\n"
                f"          comments={{src.{prop}}}\n"
                f"          showTitle={{true}}\n"
                f"          title={{tf('{child_camel}')}}\n"
                f"          currentUserId={{currentUserId}}\n"
                f"          permissions={{{{ create: permissions?.update ?? false, delete: permissions?.update ?? false }}}}\n"
                f"          onCreateComment={{handleCreateComment}}\n"
                f"          onUpdateComment={{handleUpdateComment}}\n"
                f"          onDeleteComment={{handleDeleteComment}}\n"
                f"{_mention_props}"
                f"{_reaction_props}"
                f"        />\n"
                f"      )}}"
            )

    custom_upsert_imports = '\n'.join(
        f"import {to_pascal_case(p)} from './{p}';" for p in [*custom_upsert_props, *sorted(custom_grid_props)]
    )

    # ---- Flatten edit sections (non-m2o only, edit-mode accordion) ----
    flatten_rels_raw = ctx.get('flatten_rels', [])
    non_m2o_flatten = [r for r in flatten_rels_raw if not r['is_m2o']]
    has_flatten_accordion_upsert = bool(non_m2o_flatten)

    flatten_edit_states_lines: list[str] = []
    flatten_enum_ns_hooks_upsert: list[str] = []
    flatten_enum_ns_seen_upsert: set[str] = set()
    flatten_enum_opt_setups_upsert: list[str] = []
    flatten_edit_form_data_sets_blocks: list[str] = []
    flatten_edit_section_parts: list[str] = []
    flatten_validation_parts: list[str] = []
    flatten_needs_datetime = False
    flatten_needs_boolean = False
    flatten_needs_autocomplete = False
    flatten_needs_number_field = False

    def _flatten_field_ts_type(f: dict) -> str:
        ftype = f['prop_type']
        fmt   = f.get('format')
        null  = f.get('nullable', True)
        sfx   = ' | null' if null else ''
        if ftype == 'string' and fmt in ('date', 'date-time', 'time'):
            return f'Date{sfx}'
        if ftype in ('integer', 'number'):
            return f'number{sfx}'
        if ftype == 'boolean':
            return 'boolean'
        return f'string{sfx}'

    for _flat in non_m2o_flatten:
        _prop   = _flat['prop_name']
        _target = _flat['target']
        _fields = _flat['fields']
        _rel_camel = to_camel_case(_prop)
        _target_props = _raw_def(_target, schema).get('properties', {})

        _accordion_fields_jsx: list[str] = []
        _rel_fds_lines: list[str] = []
        _all_filled_checks: list[str] = []       # any non-bool field is non-empty
        _mandatory_filled_checks: list[str] = [] # non-nullable non-bool fields are non-empty

        for _f in _fields:
            if _f.get('is_fk'):
                continue  # FK fields are read-only in edit view

            if _f.get('is_array'):
                # Array $ref (e.g., pre_check_detail.symptoms): render an
                # EditableListWrapper matching the standalone _detail
                # page's pattern. Items are submitted as repeated
                # `{prop}__{name}[]` form entries (one per item) — the
                # parent's actions.ts reads them via `data.getAll(...)`
                # as `string[]`, and the service translates them into
                # Prisma nested-create shape.
                _fname        = _f['name']
                _fcamel_label = to_camel_case(_fname)
                _item_target  = _f.get('item_target', '')
                _item_props   = _raw_def(_item_target, schema).get('properties', {})
                _item_label   = 'name' if 'name' in _item_props else 'id'
                _title_field  = to_title_case(_fname)
                _ref_var      = safe_var_name(f'{_prop}_{_fname}') + 'Ref'
                _init_var     = f'localInitial{to_pascal_case(_prop)}{to_pascal_case(_fname)}'
                _form_key     = f'{_prop}__{_fname}'
                _rel_fds_lines.append(
                    f"    ({_ref_var}.current?.getItems() ?? []).forEach((it) => formData.append('{_form_key}[]', String(it.value ?? '')));"
                )
                # State declarations go before the JSX, alongside the
                # other flatten state.
                flatten_edit_states_lines.append(
                    f"  const {_ref_var} = useRef<{{ getItems: () => EditableListWrapperItem[] }}>(null);\n"
                    f"  // eslint-disable-next-line @typescript-eslint/no-explicit-any\n"
                    f"  const [{_init_var}] = useState<EditableListWrapperItem[]>(() => (((src.{_prop} as any)?.{_fname} ?? []) as Array<{{ id: string; {_item_label}: string }}>).map((f) => ({{\n"
                    f"    id: f.id || `temp-${{Date.now()}}-${{Math.random()}}`,\n"
                    f"    value: f.{_item_label},\n"
                    f"    label: f.{_item_label},\n"
                    + record_href_line(_item_target, schema, 'f', '    ', guard_id=True)
                    + f"    originalId: f.id,\n"
                    f"  }})));"
                )
                _accordion_fields_jsx.append(
                    f"        <EditableListWrapper\n"
                    f"          ref={{{_ref_var}}}\n"
                    f"          initialItems={{{_init_var}}}\n"
                    f"          itemType=\"text\"\n"
                    f"          addButtonLabel=\"Add {_title_field}\"\n"
                    f"          showTitle={{true}}\n"
                    f"          title={{tf('{_fcamel_label}')}}\n"
                    f"          textFieldLabel=\"Name\"\n"
                    f"          textFieldPlaceholder=\"Enter name\"\n"
                    f"        />"
                )
                continue

            _fname   = _f['name']
            _ftype   = _f['prop_type']
            _fmt     = _f.get('format')
            _nullable = _f.get('nullable', True)
            _enum_vals = _f.get('enum')
            _fk_label  = to_camel_case(_fname)
            _form_key  = f'{_prop}__{_fname}'
            _sn        = safe_var_name(f'{_prop}_{_fname}')
            _fsetter   = _setter(_sn)

            _is_date = _ftype == 'string' and _fmt in ('date', 'date-time', 'time')
            _is_bool = _ftype == 'boolean'
            _is_enum = _ftype in ('integer', 'number') and isinstance(_enum_vals, list)
            _is_num  = _ftype in ('integer', 'number') and not _is_enum

            if _is_date:
                flatten_needs_datetime = True
                if _fmt == 'date':
                    _init = (f"src.{_prop}?.{_fname} ? dayjs(new Date(src.{_prop}?.{_fname} as string | Date)"
                             f".toISOString().slice(0, 10) + 'T00:00:00') : null")
                else:
                    _init = f"src.{_prop}?.{_fname} ? dayjs(src.{_prop}?.{_fname}) : null"
                flatten_edit_states_lines.append(
                    f"  const [{_sn}, set{_fsetter}] = useState<Dayjs | null>({_init});"
                )
                if _fmt == 'date':
                    _rel_fds_lines.append(
                        f"    formData.set('{_form_key}', {_sn}?.format('YYYY-MM-DD') || '');"
                    )
                else:
                    _rel_fds_lines.append(
                        f"    formData.set('{_form_key}', {_sn}?.toISOString() || '');"
                    )
                _sd = '\n          show_date={false}' if _fmt == 'time' else ''
                _st = '\n          show_time={false}' if _fmt == 'date' else ''
                _accordion_fields_jsx.append(
                    f"        <DateTimeWrapper\n"
                    f"          label={{tf('{_fk_label}')}} {_sd}{_st}\n"
                    f"          date_time={{{_sn} ? {_sn}.toDate() : null}}\n"
                    f"          onChange={{(newValue: dayjs.Dayjs | null) => set{_fsetter}(newValue)}}\n"
                    f"        />"
                )
                _check = f"{_sn} !== null"
                _all_filled_checks.append(_check)
                if not _nullable:
                    _mandatory_filled_checks.append(_check)

            elif _is_bool:
                flatten_needs_boolean = True
                flatten_edit_states_lines.append(
                    f"  const [{_sn}, set{_fsetter}] = useState<boolean>(Boolean(src.{_prop}?.{_fname}));"
                )
                _rel_fds_lines.append(
                    f"    formData.set('{_form_key}', {_sn}.toString());"
                )
                _accordion_fields_jsx.append(
                    f"        <AppFieldBoolean\n"
                    f"          label={{tf('{_fk_label}')}}\n"
                    f"          checked={{{_sn}}}\n"
                    f"          onChange={{(e) => set{_fsetter}(e.target.checked)}}\n"
                    f"        />"
                )
                # booleans always have a value — excluded from filled/mandatory checks

            elif _is_enum:
                flatten_needs_autocomplete = True
                flatten_edit_states_lines.append(
                    f"  const [{_sn}, set{_fsetter}] = useState<number | null>(src.{_prop}?.{_fname} ?? null);"
                )
                _rel_fds_lines.append(
                    f"    formData.set('{_form_key}', {_sn} !== null ? String({_sn}) : '');"
                )
                _opts_var = f'{_sn}Options'
                _full_prop = _target_props.get(_fname, {})
                _ns = _full_prop.get('x-enum-namespace')
                if _ns and _ns not in flatten_enum_ns_seen_upsert:
                    flatten_enum_ns_seen_upsert.add(_ns)
                    flatten_enum_ns_hooks_upsert.append(f"  const t{_ns} = useTranslations('{_ns}');")
                if _ns:
                    _opts = ', '.join(
                        (f"{{ value: {(v if isinstance(v, (int, float)) else (i if not str(v).lstrip('-').isdigit() else int(v)))}, "
                         f"label: t{_ns}('{(v.lower()[0]+v[1:] if isinstance(v, str) and not str(v).lstrip('-').isdigit() else str(v))}') }}")
                        for i, v in enumerate(_enum_vals)
                    )
                else:
                    _opts = ', '.join(_int_enum_option(v, i) for i, v in enumerate(_enum_vals))
                flatten_enum_opt_setups_upsert.append(f"  const {_opts_var} = [{_opts}];")
                _accordion_fields_jsx.append(
                    f"        <AppFieldSelect\n"
                    f"          options={{{_opts_var}}}\n"
                    f"          value={{{_opts_var}.find((o) => o.value === {_sn}) ?? null}}\n"
                    f"          onChange={{(newValue) => set{_fsetter}(newValue)}}\n"
                    f"          label={{tf('{_fk_label}')}}\n"
                    f"        />"
                )
                _check = f"{_sn} !== null"
                _all_filled_checks.append(_check)
                if not _nullable:
                    _mandatory_filled_checks.append(_check)

            elif _is_num:
                flatten_needs_number_field = True
                _ref_var = f'{_sn}Ref'
                flatten_edit_states_lines.append(
                    f"  const {_ref_var} = useRef<HTMLInputElement>(null);"
                )
                _rel_fds_lines.append(
                    f"    formData.set('{_form_key}', {_ref_var}.current?.value || '');"
                )
                _full_prop = _target_props.get(_fname, {})
                _mn = _full_prop.get('minimum', 0)
                _mx = _full_prop.get('maximum', 2147483647)
                _is_float = _ftype == 'number'
                _step_str = '\n          step={0.01}' if _is_float else ''
                _accordion_fields_jsx.append(
                    f"        <NumberField\n"
                    f"          label={{tf('{_fk_label}')}}\n"
                    f"          inputRef={{{_ref_var}}}\n"
                    f"          defaultValue={{src.{_prop}?.{_fname} ?? undefined}}\n"
                    f"          min={{{_mn}}}\n"
                    f"          max={{{_mx}}}{_step_str}\n"
                    f"        />"
                )
                _check = f"({_ref_var}.current?.value ?? '') !== ''"
                _all_filled_checks.append(_check)
                if not _nullable:
                    _mandatory_filled_checks.append(_check)

            else:
                # Text field — use ref
                _ref_var = f'{_sn}Ref'
                flatten_edit_states_lines.append(
                    f"  const {_ref_var} = useRef<HTMLInputElement>(null);"
                )
                _rel_fds_lines.append(
                    f"    formData.set('{_form_key}', {_ref_var}.current?.value || '');"
                )
                _ui_rows_flat = (_target_props.get(_fname, {}).get('x-ui') or {}).get('rows')
                if _ui_rows_flat is not None:
                    _ml = 'true'
                    _rows = str(int(_ui_rows_flat))
                else:
                    _ml  = 'true' if _fname == 'description' else 'false'
                    _rows = '4'   if _fname == 'description' else 'undefined'
                _accordion_fields_jsx.append(
                    f"        <AppFieldText\n"
                    f"          label={{tf('{_fk_label}')}}\n"
                    f"          inputRef={{{_ref_var}}}\n"
                    f"          defaultValue={{src.{_prop}?.{_fname} || ''}}\n"
                    f"          multiline={{{_ml}}}\n"
                    f"          rows={{{_rows}}}\n"
                    f"        />"
                )
                _check = f"({_ref_var}.current?.value ?? '') !== ''"
                _all_filled_checks.append(_check)
                if not _nullable:
                    _mandatory_filled_checks.append(_check)

        if _accordion_fields_jsx:
            flatten_edit_section_parts.append(
                f"      <AppSection label={{te('{_rel_camel}')}}>\n"
                + '\n'.join(_accordion_fields_jsx) + '\n'
                + f"      </AppSection>"
            )

        if _rel_fds_lines:
            flatten_edit_form_data_sets_blocks.append('\n'.join(_rel_fds_lines))

        # Validation: if any non-bool field has a value, all mandatory ones must be filled
        if _all_filled_checks and _mandatory_filled_checks:
            _rel_label = ' '.join(w.capitalize() for w in _prop.split('_'))
            _any_expr = ' ||\n      '.join(_all_filled_checks)
            _all_mandatory_expr = ' &&\n      '.join(_mandatory_filled_checks)
            flatten_validation_parts.append(
                f"    if (\n"
                f"      ({_any_expr}) &&\n"
                f"      !({_all_mandatory_expr})\n"
                f"    ) {{\n"
                f"      setError('{_rel_label}: all required fields must be filled when providing data.');\n"
                f"      return;\n"
                f"    }}"
            )

    # Merge flatten states/opts into existing strings
    _flatten_states_str = '\n'.join(flatten_edit_states_lines)
    all_states_merged = '\n'.join(filter(None, [all_states, _flatten_states_str]))
    _flatten_fds_str = '\n'.join(flatten_edit_form_data_sets_blocks)
    parent_form_data_sets_merged = '\n'.join(filter(None, [parent_form_data_sets, _flatten_fds_str]))
    _all_enum_ns_hooks = '\n'.join(enum_ns_hooks + flatten_enum_ns_hooks_upsert)
    _all_enum_opt_setups = '\n'.join(enum_opt_setups + entity_select_opt_setups + flatten_enum_opt_setups_upsert)
    _flatten_validation_code = '\n\n'.join(flatten_validation_parts)
    _child_validation_code_merged = '\n\n'.join(filter(None, [child_validation_code, _flatten_validation_code]))

    # Issue #1285: the self-only account view asks for the current password
    # on the account settings form. It is posted as `current_password`
    # and checked by the Server Action through confirmCredentialChange().
    credential_confirmation = bool(
        ctx.get('credential_confirmation') and ctx.get('can_update')
    )
    if credential_confirmation:
        all_states_merged = '\n'.join(filter(None, [
            all_states_merged,
            "  const [currentPassword, setCurrentPassword] = useState('');",
            "  const [mfaCode, setMfaCode] = useState('');",
        ]))
        parent_form_data_sets_merged = '\n'.join(filter(None, [
            parent_form_data_sets_merged,
            "    formData.set('current_password', currentPassword);",
            "    formData.set('mfa_code', mfaCode);",
        ]))
        all_parent_fields_jsx = '\n'.join(filter(None, [
            all_parent_fields_jsx,
            "      <AppFieldInput\n"
            "        label={tcred('currentPassword')}\n"
            "        type=\"password\"\n"
            "        name=\"current_password\"\n"
            "        autoComplete=\"current-password\"\n"
            "        helperText={tcred('currentPasswordHelp')}\n"
            "        value={currentPassword}\n"
            "        onChange={setCurrentPassword}\n"
            "        fullWidth\n"
            "        margin=\"normal\"\n"
            "      />",
            # With MFA on, a password or email change also needs a TOTP or
            # recovery code (confirmCredentialChange()); the field shows only
            # for an account whose stored state has MFA on.
            "      {Boolean(src.mfa_enabled) && (\n"
            "        <AppFieldInput\n"
            "          label={tcred('mfaCode')}\n"
            "          name=\"mfa_code\"\n"
            "          autoComplete=\"one-time-code\"\n"
            "          helperText={tcred('mfaCodeHelp')}\n"
            "          value={mfaCode}\n"
            "          onChange={setMfaCode}\n"
            "          fullWidth\n"
            "          margin=\"normal\"\n"
            "        />\n"
            "      )}",
        ]))

    # AppFieldText / AppFieldBoolean / useCallback / useRef are imported unconditionally
    # by the template but rendered into the JSX/hook body from many independent code
    # paths above (editable field, readonly display, bridge parent display, flatten
    # accordion sections, ...). Rather than re-deriving every path's boolean condition
    # (fragile, easy to miss a branch and break a build), search the assembled output
    # text itself — cheap and can't drift from the code that actually emits these
    # identifiers (cmd_529).
    _rendered_body_text = '\n'.join(filter(None, [
        all_parent_fields_jsx,
        child_grid_components,
        indep_list_readonly_jsx,
        '\n'.join(flatten_edit_section_parts),
    ]))
    uses_app_field_text = 'AppFieldText' in _rendered_body_text
    uses_app_field_boolean = 'AppFieldBoolean' in _rendered_body_text
    # x-readonly relation/image fields (cmd_642) render AppFieldRelation /
    # ImageDisplay via the shared _readonly_display_field renderer even when
    # this entity has no *editable* relation or image field — same
    # text-search rationale as uses_app_field_text/uses_app_field_boolean
    # above (cmd_529): re-deriving every path's boolean condition is fragile
    # and easy to miss a branch.
    uses_app_field_relation = 'AppFieldRelation' in _rendered_body_text
    uses_image_display = 'ImageDisplay' in _rendered_body_text
    uses_use_callback = bool(parent_rels_raw) or bool(selector_oto_rels)
    # useRef is declared from several independent paths (top-level text/number
    # field refs, child-list/grid refs, flatten-section refs) — same
    # text-search approach as above rather than re-deriving each path's
    # condition (cmd_529).
    uses_use_ref = 'useRef<' in '\n'.join(filter(None, [parent_refs, child_variables, all_states_merged]))
    # cmd_830: only relations whose FK field declares x-autocomplete-context
    # get the live-refetch initialOptions treatment (see the rel_opt_setups
    # loop above), which is the only path that needs useEffect here.
    uses_use_effect = any_ctx_fields or bool(inline_create_used)

    _upsert_ctx = {
        'has_mention_fields':       bool(mention_props),
        'credential_confirmation':  credential_confirmation,
        'parent_refs':              parent_refs,
        'all_states':               all_states_merged,
        'all_parent_fields_jsx':    all_parent_fields_jsx,
        'parent_form_data_sets':    parent_form_data_sets_merged,
        'child_variables':          child_variables,
        'child_imports':            child_imports,
        'child_grid_setup':         child_grid_setup,
        'child_form_data_handling': child_form_data_handling,
        'child_validation_code':    _child_validation_code_merged,
        'uses_set_error':           'setError(' in _child_validation_code_merged,
        'child_grid_components':    child_grid_components,
        'has_indep_list_children':  has_indep_list_children,
        'indep_list_readonly_jsx':  indep_list_readonly_jsx,
        'form_upsert_params':       form_upsert_params,
        'can_continue':             can_save_and_continue(ctx),
        'enum_ns_hooks':           _all_enum_ns_hooks,
        'enum_opt_setups':          _all_enum_opt_setups,
        'rel_opt_setups':           '\n'.join(rel_opt_setups),
        'inline_create_imports':    inline_create_imports,
        'inline_create_dialogs_jsx': inline_create_dialogs_jsx,
        'is_inline_create_target':  bool(ctx.get('is_inline_create_target')) and bool(ctx.get('can_create')) and not ctx.get('is_payment'),
        'child_entity_rel_opt':     child_entity_rel_option_setups,
        'validation_call':          validation_call,
        'exclusive_parent_error_fields': _exclusive_parent_error_fields(ctx, schema),
        'comment_children_jsx':     '\n'.join(comment_jsx_parts),
        'comment_add_id_expr':      comment_add_id_expr,
        'custom_upsert_imports':    custom_upsert_imports,
        'has_children':             has_children,
        'has_comment_children':     has_comment_children,
        'has_many_to_one':          has_many_to_one or bool(enum_int_props) or bool(enum_str_props) or bool(entity_select_props) or flatten_needs_autocomplete,
        'has_field_select':         bool(enum_int_props) or bool([p for p in enum_str_props if _native_enum_ns(filtered_props[p]) != TIMEZONE_ENUM_NAMESPACE]) or bool(entity_select_props) or flatten_needs_autocomplete,
        'uses_timezone_select':     bool(timezone_select_props),
        'has_entity_autocomplete':  bool(parent_rels_raw) or bool(selector_oto_rels) or uses_app_field_relation,
        'uses_image_display':       uses_image_display,
        'has_child_entity_autocomplete': bool(child_entity_rel_opt),
        # child_grid_setup (built above, line ~3930) is checked here in
        # addition to _rendered_body_text: an inline datagrid child with a
        # date/date-time/time field has _new_prop_val() embed a literal
        # `dayjs().toISOString()` call into that child's create_body, which
        # is rendered into this same parent FormUpsert file via
        # child_grid_setup — a code path _rendered_body_text (defined below)
        # doesn't include. Without this, such a call site was reflected in
        # neither the parent's own date_time_props/flatten_needs_datetime nor
        # the 'DateTimeWrapper' substring fallback, so it silently bypassed
        # this gate and produced an unimported `dayjs` reference (cmd_704
        # [2-c]).
        'has_datetime_props':       bool(date_time_props) or flatten_needs_datetime or 'dayjs(' in child_grid_setup,
        # Split from has_datetime_props (cmd_1007): `dayjs()` itself is
        # called unconditionally in every date_time_props getter's
        # initializer (even when the field's own setter/JSX widget is
        # skipped below for being excluded from x-display.form -- its
        # current value must still round-trip for submission), so
        # has_datetime_props above stays keyed off the *unfiltered*
        # date_time_props list. DateTimeWrapper's JSX, in contrast, is
        # only emitted for a field that actually reaches _ordered_fields --
        # an x-display.form-excluded date field needs the former without
        # the latter (e.g. asn_status: a readonly date field elsewhere
        # already needs DateTimeWrapper via the substring check below, but
        # has zero editable date_time_props, so it must NOT import dayjs).
        'needs_datetime_wrapper':   any(_displayed(p) for p in date_time_props) or flatten_needs_datetime or 'DateTimeWrapper' in _rendered_body_text or 'dayjs(' in child_grid_setup,
        'has_image_props':          bool(image_props),
        'has_single_attachment_upload': bool(file_uri_props) or bool(direct_attachment_rels),
        'has_direct_attachment_fk': bool(direct_attachment_rels),
        'uses_single_attachment_display': 'SingleAttachmentDisplay' in _rendered_body_text,
        'has_number_props':         bool(number_props) or flatten_needs_number_field,
        'has_boolean_props':        bool(boolean_props) or flatten_needs_boolean,
        'has_flatten_accordion_upsert': has_flatten_accordion_upsert,
        'flatten_edit_sections':    '\n'.join(flatten_edit_section_parts),
        'uses_format_label_value':  uses_format_label_value,
        'uses_decimal_format':      uses_decimal_format,
        'has_box_import':           has_box_import,
        'uses_app_field_text':      uses_app_field_text,
        'uses_app_field_boolean':   uses_app_field_boolean,
        'uses_use_callback':        uses_use_callback,
        'uses_use_ref':             uses_use_ref,
        'uses_use_effect':          uses_use_effect,
    }
    # useState is declared by many independent fragments (field states, the
    # child grids, the inline-create dialogs...). The form's own error state
    # now lives in useEntityForm, so the template's `react` import only needs
    # useState when one of those fragments declares it -- same text-search
    # approach as uses_use_ref above.
    _upsert_ctx['uses_use_state'] = any(
        isinstance(v, str) and re.search(r'\buseState\b', v)
        for v in _upsert_ctx.values()
    )
    return _upsert_ctx


# ---------------------------------------------------------------------------
# scripts/generated/seed-entities.ts context
# ---------------------------------------------------------------------------

# Internal marker/bridge-target entities (the generic comment/attachment/
# approval/notification system's polymorphic "owner" side) declare every
# core x-generate flag False — no list/view/new/edit/delete page and no API
# route is ever generated for them, so a permission row keyed to their name
# would be inert (nothing consumes it). 'approvable' is the motivating
# example; 'commentable'/'attachable'/'notification' share the identical
# structural signature (same raw/view split shape, same all-False
# x-generate) and are excluded by the same generalized rule rather than a
# second hardcoded name, mirroring the core-flags check extract_entities()
# already uses to skip internal models.
_SEED_ENTITY_CORE_FLAGS = ('list', 'view', 'new', 'edit', 'delete', 'api')


def _seed_entity_is_internal_only(bare_key: str, defs: dict) -> bool:
    x_generate = defs.get(bare_key, {}).get('x-generate') or {}
    if not x_generate:
        return False
    return all(x_generate.get(f) is False for f in _SEED_ENTITY_CORE_FLAGS)


def _seed_entity_is_self_only_admin_bypass(bare_key: str, defs: dict) -> bool:
    """True when `bare_key` (or its raw twin) declares
    `x-self-only: {admin_bypass: true}` — the schema-driven,
    entity-name-agnostic reason 'setting' alone is excluded: an
    Administrator already reaches it via trySelfOnlyAdminBypass()
    (lib/authz.ts, driven by lib/self_only_admin_bypass_entities.ts), so a
    redundant grant-all-permissions entry is unnecessary. A proxy view with
    no such declaration (e.g. a demo fixture like 'setting1') carries no
    self-only semantics and must NOT be excluded by this check — only
    entities that actually opt into x-self-only admin_bypass are.

    Two-level lookup, same order build_context.py's per-entity context
    builder uses for the identical x-self-only declaration: the view/
    pass-through definitions key first (where a proxy view like 'setting'
    keeps its own x-self-only, never merged into the shared raw model it
    proxies), falling back to the raw ('__'-prefixed) entity for the
    ordinary paired-entity case.
    """
    is_self_only, admin_bypass = get_self_only_flags(defs.get(bare_key, {}) or {})
    if not is_self_only:
        raw_defn = defs.get(f'__{bare_key}') or defs.get(bare_key) or {}
        is_self_only, admin_bypass = get_self_only_flags(raw_defn)
    return is_self_only and admin_bypass


def _seed_entity_x_generate(bare_key: str, defs: dict) -> dict:
    """Resolve `bare_key`'s x-generate block, same two-level lookup order
    used elsewhere in this file and in context.py's `_target_has_module()`:
    the view/pass-through key first (where a proxy view carries its own
    x-generate directly), falling back to the raw ('__'-prefixed) twin for
    the ordinary split-pair case."""
    gen = defs.get(bare_key, {}).get('x-generate')
    if not isinstance(gen, dict):
        gen = defs.get(f'__{bare_key}', {}).get('x-generate')
    return gen if isinstance(gen, dict) else {}


def _seed_entity_is_primary(bare_key: str, view_defn: dict) -> bool:
    """True when `bare_key` names its own underlying Prisma model
    (build_context.py's `parent == model`, the gate `import_eligible`
    requires) rather than rerouting to a DIFFERENT entity's model (a
    proxy view, e.g. 'setting1' -> 'user'). An ordinary raw/view
    split pair's view half (allOf referencing its own '__{bare_key}' raw
    twin) is still primary -- only a proxy view whose allOf target is some
    OTHER entity's name is not."""
    all_of = view_defn.get('allOf')
    if not all_of:
        return True  # bare 'entity' with a direct id: no split, no proxy
    own_raw_ref = f'#/definitions/__{bare_key}'
    for item in all_of:
        ref = item.get('$ref') if isinstance(item, dict) else None
        if ref and ref != own_raw_ref:
            return False
    return True


def _seed_entity_grant_flags(bare_key: str, defs: dict, is_primary: bool) -> dict:
    """Per-operation grant flags for `bare_key`, mirroring the exact
    can_create/can_update/can_delete/can_list/can_view boolean derivation
    build_context.py's per-entity context builder uses (build_context.py
    ~line 1548-1554: `gen_cfg.get(<key>, True) is not False`) — this is
    the SAME formula, not a re-guess, so a route/button build_context.py
    would omit is never granted here either.

    grant-all-permissions.ts's job is to grant Administrator only what the
    generated app can actually do, never more:
      create -> x-generate.new     (gates app/[locale]/{entity}/new/page.tsx
                                     and the POST route — build_context.py
                                     `can_create`)
      update -> x-generate.edit    (gates .../edit/[id]/page.tsx and the
                                     PUT route — `can_update`)
      delete -> x-generate.delete  (gates the DELETE route and, in the
                                     generated list page, whether
                                     `removeAction` is even passed to the
                                     shared DataGrid component —
                                     `can_delete`)
      read   -> x-generate.list OR x-generate.view (a single Permission.read
                                     column backs both the list-page GET and
                                     the detail-page GET; granting it is
                                     meaningful as long as either page/route
                                     exists — `can_list`, `can_view`)
      import -> x-generate.import  (build_context.py's own
                                     `import_eligible` formula,
                                     build_context.py ~line 1966-1977:
                                     primary entity AND x-import-key AND
                                     x-generate.import AND (can_create OR
                                     can_update); `is_primary` is this
                                     candidate's own has_direct_id/
                                     is_proxy_view classification from the
                                     caller, the same distinction that
                                     drives build_context.py's `parent ==
                                     model` check)
    """
    gen = _seed_entity_x_generate(bare_key, defs)
    can_create = gen.get('new',    True) is not False
    can_update = gen.get('edit',   True) is not False
    can_delete = gen.get('delete', True) is not False
    can_list   = gen.get('list',   True) is not False
    can_view   = gen.get('view',   True) is not False
    import_flag = gen.get('import', True) is not False

    has_import_key = bool(
        defs.get(bare_key, {}).get('x-import-key')
        or defs.get(f'__{bare_key}', {}).get('x-import-key')
    )
    import_eligible = (
        is_primary and has_import_key and import_flag and (can_create or can_update)
    )

    return {
        'create': can_create,
        'read':   can_list or can_view,
        'update': can_update,
        'delete': can_delete,
        'import': import_eligible,
    }


def seed_entities_context(schema: dict) -> dict:
    """Build context for scripts/generated/seed-entities.ts.

    Derives the "independent entity" population `scripts/grant-all-
    permissions.ts` (a development / verification tool, NOT the production
    seed) grants Administrator CRUD on -- and, per entity, WHICH of
    create/read/update/delete/import that grant may actually include
    (`seed_entity_grants`, see `_seed_entity_grant_flags`). requireRecordPermission()
    (lib/authz.ts, called from actions.ts.jinja2) checks permissions keyed to
    each entity's own VIEW/route name (`parent`), not the underlying
    Prisma model — so a proxy view sharing a model with other views (e.g.
    a demo fixture like 'setting1' sharing a model with 'setting2') needs
    its own grant; granting only the shared raw model's name would leave
    every proxy view's own route ungranted.

    Grant-all-permissions must never grant an operation the generated app
    cannot actually perform for that entity (x-generate.new/edit/delete
    false suppresses the corresponding page/route entirely -- see
    _seed_entity_grant_flags for the exact per-operation mapping) --
    otherwise a button that should not exist (e.g. the "+" create button
    when x-generate.new is false) renders anyway because Permission.create
    is true, and 404s when clicked.

    An entity name is independent (i.e. gets its own grant) when it
    satisfies all of:

    1. It is a key of schema['definitions'] (not a Python-injected
       system_first table — this structurally excludes audit_log and
       mfa_recovery_code, neither of which is ever a definitions key; see
       db_helpers_context's system_first list for the analogous case).
    2. It either has an 'id' property directly (bare 'entity', or the
       '__entity' raw twin of a raw/view split pair — same resolution
       db_helpers_context uses for its deletion-order base_entities), OR
       it is a proxy view (an allOf-wrapper referencing another entity)
       — the latter is what makes setting1/setting2-shaped
       demo fixtures newly eligible; a raw '__'-prefixed entity is never
       itself treated as a proxy view (it IS the id-bearing side).
    3. It is not an internal-only marker/bridge-target entity (see
       _seed_entity_is_internal_only above).
    4. It does not declare `x-self-only: {admin_bypass: true}` (see
       _seed_entity_is_self_only_admin_bypass above) — 'setting' is the
       only entity this currently excludes; a proxy view without that
       declaration (setting1-8 in the proj_c demo fixtures) is included.
    """
    defs = schema['definitions']

    candidates: set[str] = set()
    is_primary_by_name: dict[str, bool] = {}
    for key, defn in defs.items():
        if key.endswith('_input'):
            continue
        bare_key = key[2:] if key.startswith('__') else key

        has_direct_id = defn.get('type') == 'object' and 'id' in defn.get('properties', {})
        is_proxy_view = not has_direct_id and not key.startswith('__') and 'allOf' in defn
        if not has_direct_id and not is_proxy_view:
            continue

        if _seed_entity_is_internal_only(bare_key, defs):
            continue
        if _seed_entity_is_self_only_admin_bypass(bare_key, defs):
            continue
        candidates.add(bare_key)
        # The view-side definition (bare_key itself, falling back to the
        # raw twin for an entity with no separate view entry) is where
        # allOf lives -- see _seed_entity_is_primary.
        view_defn = defs.get(bare_key) or defs.get(f'__{bare_key}') or {}
        is_primary_by_name[bare_key] = _seed_entity_is_primary(bare_key, view_defn)

    entity_names = sorted(candidates)
    return {
        'seed_entity_names': entity_names,
        'seed_entity_grants': {
            name: _seed_entity_grant_flags(name, defs, is_primary_by_name[name])
            for name in entity_names
        },
    }
