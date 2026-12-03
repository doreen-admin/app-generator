"""EntityContext: pre-computed data for template rendering.

All logic lives here. Templates receive plain data structures with no
computation needed — just iteration and conditionals on boolean flags.
"""
from dataclasses import dataclass
from typing import Optional

from helpers.naming import to_pascal_case, to_camel_case
from version_of import version_of_entities
from helpers.type_mapping import get_ts_type
from helpers.schema_helpers import (
    filter_fields,
    get_parent_relationships,
    get_detail_relation_name,
    is_optional_fk_to_parent,
    get_one_to_one_rels,
    get_detail_ref_rels,
    get_flatten_rels,
    get_entity_properties,
    get_direct_attachment_fk_props,
    is_write_only_prop,
    get_write_only_field_names,
)
from helpers.bridge_direction import bridge_names, collect_parent_bridge_fk_props


def _raw_def(entity_name: str, schema: dict) -> dict:
    """Resolve a bare/view model name to its raw entity dict — scalar/FK
    properties, x-readonly-fields, x-gdpr-mode, x-display, x-bridge etc. all
    live on the raw ('__'-prefixed) entity, not the view. Falls back to the
    bare view for entities with no raw counterpart (e.g. 'setting', which
    proxies the 'user' view instead of having its own raw twin)."""
    defs = schema.get('definitions', {})
    return defs.get(f'__{entity_name}', {}) or defs.get(entity_name, {})


def _target_has_write_only_fields(target: str, schema: dict) -> bool:
    """True when `target` declares at least one write-only field (password,
    api_key, ...) -- mirrors build_context.py's
    _write_only_narrowed_include() gate so the generated TS type for a
    relation to `target` matches the narrowed `{ id, label }` shape that
    function emits for the Prisma fetch (subtask_854b)."""
    if not target:
        return False
    return bool(get_write_only_field_names(_raw_def(target, schema).get('properties', {}) or {}))


# ---------------------------------------------------------------------------
# Data structures passed to templates
# ---------------------------------------------------------------------------

@dataclass
class FieldInfo:
    name: str
    ts_type: str
    optional: bool = False


@dataclass
class RelInfo:
    relation_name: str   # resolved from detail def (e.g. "organization", not "organization_id")
    target: str          # entity name (e.g. "organization")
    label_field: str     # for XxxOption types (usually "name")
    # True when `target` carries write-only fields (password/api_key-shaped
    # columns) and build_context.py's _write_only_narrowed_include()
    # therefore narrows this relation's Prisma fetch to `{ id, label_field }`
    # (see subtask_854b). The TS type must mirror that narrowing -- the
    # full `{{ target | pascal_case }}` type declares those write-only
    # columns as required fields the actual (select-narrowed) value never
    # has, which fails to type-check otherwise.
    write_only_narrowed: bool = False


@dataclass
class ChildContext:
    name: str            # entity name (e.g. "shift_assignment")
    property_name: str   # array property on parent (e.g. "shift_assignments")
    output_type: Optional[str]
    fields: list[FieldInfo]
    relationships: list[RelInfo]   # many-to-one rels within this child
    declare_type: bool   # False when this child type was already declared earlier
    # Same rationale as RelInfo.write_only_narrowed, for a to-many child
    # relation (e.g. role.users / organization.users) whose child_include_entries
    # (build_context.py) narrows to `{ id, name }` rows.
    write_only_narrowed: bool = False


@dataclass
class OneToOneChildInfo:
    property_name: str   # e.g. "approval_requests"
    child_name: str      # e.g. "approval_request"
    fields: list[FieldInfo]
    relationships: list[RelInfo]


@dataclass
class OneToOneRelInfo:
    relation_name: str       # e.g. "approvable"
    target: str              # e.g. "approvable"
    children: list[OneToOneChildInfo]


@dataclass
class ReverseOtoRelInfo:
    prop_name: str           # TypeScript property name, e.g. "checkup_judgment"
    relation_name: str       # Prisma relation field name (may differ), e.g. "judgement"
    target: str              # entity name, e.g. "checkup_judgment"
    label_field: str         # field to show as display value
    label_field_is_date: bool


@dataclass
class FlattenRelInfo:
    prop_name: str           # TypeScript property name, e.g. "lifestyle"
    relation_name: str       # Prisma relation name (may differ), e.g. "lifestyle"
    target: str              # entity name, e.g. "lifestyle"
    is_m2o: bool             # True when FK lives in the parent model


@dataclass
class DirectAttachmentRelInfo:
    """A field declaring `x-relationship: { target: attachment, type: direct }`
    (cmd_788). `attachment` has no generated pascal-case type (it is never
    independently generated), so FormViewProps.src inlines the attachment
    row's shape here rather than referencing `{{ target | pascal_case }}`
    like parent_rels does."""
    relation_name: str       # Prisma relation name, e.g. "profile_picture"


@dataclass
class EntityContext:
    parent: str
    model: str
    import_targets: list[str]       # deduped external type imports
    parent_fields: list[FieldInfo]
    parent_rels: list[RelInfo]      # many-to-one relationships on parent
    option_types: list[RelInfo]     # XxxOption types to emit (target != model)
    children: list[ChildContext]
    form_view_fields: list[FieldInfo]   # parent fields minus timestamps
    all_option_targets: list[str]       # for FormUpsertProps allXxx / xxxPermissions
    one_to_one_rels: list[OneToOneRelInfo]  # one-to-one outbound FK rels with nested children
    reverse_oto_rels: list[ReverseOtoRelInfo]  # reverse OTO: FK in target pointing back to this model
    flatten_rels: list[FlattenRelInfo]         # flatten rels: shown as collapsible accordion in detail view
    flatten_detail_imports: list[tuple[str, str]] = ()  # (type_name, module_name) for *_detail flatten targets
    inline_flatten_types: list[dict] = ()      # flatten targets without their own module; [{name, fields}]
    entity_view_components: list[dict] = ()    # custom components rendered in FormView; [{name, path?}]
    entity_edit_components: list[dict] = ()    # custom components rendered in FormUpsert; [{name, path?}]
    reaction_value_type: str = 'number'        # runtime type of the reaction 'type' constant (see generate_types.extract_named_constants)
    comment_has_mention: bool = False          # this entity's comment thread supports @mention (cmd_522) — gates FormViewProps.canViewUserProfile/mentionUserContext
    direct_attachment_rels: list[DirectAttachmentRelInfo] = ()  # x-relationship type:direct FK -> attachment (cmd_788)
    attachment_type_ts: str = 'number'         # TS type of attachment.type, shared by every direct_attachment_rels entry


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

_TIMESTAMP_FIELDS = {'created_at', 'updated_at', 'creator_id'}


def _dedupe_ordered(items):
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def build_entity_context(entity: dict, schema: dict) -> EntityContext:
    """Convert a raw EntityRelation dict + schema into a flat EntityContext for templates."""
    parent = entity['parent']
    model = entity['model']
    def_key = entity['definition_key']
    generate_config = entity.get('generate_config', {})
    children_raw = entity.get('children', [])

    # collect_parent_bridge_fk_props(): an x-bridge parent gets a synthesized
    # `<bridge>_id` one-to-one bridge FK in model_def BEFORE any one-to-one-rel
    # detection below -- mirrors build_context.py's identical injection, so
    # both see the same bridge relations.
    model_def = _raw_def(model, schema)
    _parent_bridge_fks = collect_parent_bridge_fk_props(model, schema)
    if _parent_bridge_fks:
        model_def = {**model_def, 'properties': {**model_def.get('properties', {}), **_parent_bridge_fks}}
    filtered_props = filter_fields(
        model_def.get('properties', {}),
        generate_config.get('fields'),
    )

    # TS type of the comment-reactions `type` value (plain `number` for legacy
    # Int-with-magic-numbers x-internal fields, or the nativeEnum literal union
    # once reaction.type has been migrated to a Prisma enum — cmd_446 Class A).
    # Needed by types.ts.jinja2's CommentReactionSummary/reactionCounts/myReactionTypes.
    from generators import reaction_type_ts, attachment_type_ts
    _reaction_value_type = reaction_type_ts(schema)

    # Direct-attachment FK rels (cmd_788): x-relationship type:direct fields.
    # merged_def isn't built yet at this point, so use model_def directly --
    # get_direct_attachment_fk_props only reads properties/required, both
    # already present on model_def before the filtered_props merge below.
    _direct_attachment_rels = [
        DirectAttachmentRelInfo(relation_name=r['relation_name'])
        for r in get_direct_attachment_fk_props(model_def)
    ]
    _attachment_type_ts = attachment_type_ts(schema) if _direct_attachment_rels else 'number'

    # Many-to-one relationships on parent (using filtered props)
    merged_def = {**model_def, 'properties': filtered_props}
    rels_raw = get_parent_relationships(merged_def)

    required_set = set(model_def.get('required') or [])
    parent_fields = []
    for k, v in filtered_props.items():
        # write-only fields (password, api_key, ... — see is_write_only_prop())
        # never reach the client: get{{Parent}}Detail() (getters.ts.jinja2)
        # strips them from its returned object (cmd_801), so the TS type
        # this object is assigned to must not declare them either.
        if is_write_only_prop(v):
            continue
        ts_type = get_ts_type(v)
        # Fields not in required and without a JSON schema default are nullable in Prisma
        # (generated as optional columns with no DB default). Reflect this in TypeScript
        # if null isn't already declared. Fields with a 'default' key keep their Prisma
        # @default and remain non-nullable.
        if (k not in required_set
                and 'default' not in v
                and 'null' not in ts_type
                and ts_type not in ('any', 'any[]')):
            ts_type = ts_type + ' | null'
        parent_fields.append(FieldInfo(k, ts_type))
    parent_fields.append(FieldInfo('creator_id', 'string | null'))  # enforce id as string for permissions

    # Virtual columns: fields in x-display.table absent from both properties and relation
    # names ({field}_id in properties). Fields derived from FK relations are handled by
    # the existing relation system and must NOT be duplicated as virtual columns.
    xdisplay_ctx = model_def.get('x-display', {})
    _xdt: list | None = None
    if isinstance(xdisplay_ctx, list):
        _xdt = xdisplay_ctx
    elif isinstance(xdisplay_ctx, dict) and isinstance(xdisplay_ctx.get('table'), list):
        _xdt = xdisplay_ctx['table']
    if _xdt:
        for _item in _xdt:
            _fn = list(_item.keys())[0]
            _is_prop = _fn in filtered_props
            _is_rel  = f'{_fn}_id' in filtered_props
            if not _is_prop and not _is_rel:
                parent_fields.append(FieldInfo(_fn, 'string', optional=True))

    # Compute all OTO rels early so we can split and use for FK-name exclusions
    oto_rels_early = get_one_to_one_rels({**model_def, 'properties': filtered_props}, schema)
    _auto_create_oto_early = [r for r in oto_rels_early if not r['is_selector']]
    # An x-bridge bridge row reaches the client as `{ id }` only: its children
    # are returned at the top level of the detail (get<Parent>Detail), typed
    # as a regular child below.
    _xbridge_targets = bridge_names(schema)
    _auto_create_oto_early = [
        {**r, 'children': []} if r['target'] in _xbridge_targets else r
        for r in _auto_create_oto_early
    ]
    _selector_oto_early    = [r for r in oto_rels_early if r['is_selector']]
    _all_oto_prop_names = {r['prop_name'] for r in oto_rels_early}

    # Remove all OTO relations from the m2o-style list. Selector OTO is re-added
    # below as a parent_rel (autocomplete UI). Auto-create OTO (commentable/
    # approvable bridges) is handled via the dedicated `one_to_one_rels` list
    # downstream — letting it stay here would produce duplicate type fields,
    # duplicate includes, and bogus initial/search option props.
    rels_raw = [r for r in rels_raw if r['prop_name'] not in _all_oto_prop_names]

    # Dedupe by target for import purposes only (each target type imported once)
    seen_targets: dict[str, dict] = {}
    for r in rels_raw:
        seen_targets.setdefault(r['target'], r)
    relationship_targets = list(seen_targets.values())

    # All many-to-one rels (not deduplicated) — derive relation name from prop_name directly
    parent_rels = [
        RelInfo(
            relation_name=r['prop_name'].removesuffix('_id'),
            target=r['target'],
            label_field=r.get('label_field', 'name'),
            write_only_narrowed=_target_has_write_only_fields(r['target'], schema),
        )
        for r in rels_raw
    ]

    # All OTO FK props are excluded from form_view_fields — the selector OTO rels will be
    # displayed through parent_rels (like many-to-one), and auto-create OTO via nested includes
    # write-only fields (password, api_key, ... — see is_write_only_prop())
    # are declared optional here rather than excluded: get{{Parent}}Detail()
    # (getters.ts.jinja2, cmd_801) never populates them on the read path, so
    # FormView.tsx (which no longer renders them at all — see
    # form_view_context()'s write_only_props skip) never sees a value. But
    # FormUpsertProps intersects this same `src` type below, and
    # FormUpsert.tsx legitimately reads `src.password ?? ''` as the initial
    # (always-blank) value for its password-change input -- the field must
    # stay in the type, just as optional/possibly-undefined.
    form_view_fields = [
        FieldInfo(k, get_ts_type(v, for_view_props=True), optional=is_write_only_prop(v))
        for k, v in filtered_props.items()
        if k not in _TIMESTAMP_FIELDS and k not in _all_oto_prop_names
    ]

    # Child many-to-one rels — needed early for import target and option calculation.
    # Exclude list children: they are independent entities managed on their own pages,
    # so their FK dropdown options are not needed in this form.
    child_rels_early = []
    for child_raw in children_raw:
        if child_raw.get('output_type') == 'list':
            continue
        child_def = _raw_def(child_raw['name'], schema)
        if child_def.get('properties'):
            child_rels_early.extend(get_parent_relationships(child_def))

    # Only import auto-create OTO child rel targets that have their own generated types
    def _has_generated_types(target: str) -> bool:
        view = schema['definitions'].get(target, {})
        gen = view.get('x-generate') or {}
        return any(gen.get(k) for k in ('list', 'view', 'new', 'edit', 'delete', 'api'))

    oto_child_rel_targets = [
        cr['target']
        for oto in _auto_create_oto_early
        for c in oto['children']
        for cr in c['child_rels']
        if cr['target'] != oto['target'] and _has_generated_types(cr['target'])
    ]

    # Selector OTO rels are treated like many-to-one for display and type generation
    # Add them to parent_rels so they get RelInfo, XxxOption types, and autocomplete UI
    for r in _selector_oto_early:
        parent_rels.append(RelInfo(
            relation_name=r['relation_name'],
            target=r['target'],
            label_field=r['label_field'],
            write_only_narrowed=_target_has_write_only_fields(r['target'], schema),
        ))

    # Reverse OTO rels (FK lives in target, not in this model) — display-only in detail view
    _reverse_oto_early = get_detail_ref_rels(parent, {**model_def, 'properties': filtered_props}, schema)

    # Flatten rels (x-outputType: flatten on non-array $ref, view extension)
    _flatten_rels_raw = get_flatten_rels(parent, {**model_def, 'properties': filtered_props}, schema)
    # Only non-m2o flatten rels need new type imports (m2o targets are already in parent_rels)
    _flatten_non_m2o_targets = [r['target'] for r in _flatten_rels_raw if not r['is_m2o']]
    # Each flatten target falls into one of three buckets:
    #   1. $ref explicitly targets the raw ('__'-prefixed) form of an entity
    #      that also has its own view (was a '_detail'-suffixed $ref
    #      pre-Stage4) → import via the view's module, `flatten_detail_imports`.
    #   2. Bare target that has its own generated module (own page or API) —
    #      either the view itself carries x-generate, or (schema not yet
    #      migrated through the raw/view split) the raw form carries
    #      x-generate directly. Imported normally via `import_targets`.
    #   3. Bare target with NO generated module anywhere (embedded one-to-one
    #      with no x-generate at all, e.g. `checkup_result`). There is no
    #      `lib/<target>/types.ts` to import from, so declare the type inline
    #      in this entity's `types.ts`.
    _USER_GENERATE_FLAGS = ('list', 'view', 'new', 'edit', 'delete', 'api')

    def _target_has_module(t: str) -> bool:
        defs = schema.get('definitions', {})
        for key in (t, f'__{t}'):
            defn = defs.get(key)
            if not isinstance(defn, dict):
                continue
            gen = defn.get('x-generate')
            if not isinstance(gen, dict):
                continue
            # extract_entities skips an entity only when every user-facing flag
            # is explicitly False; default for missing flags is True.
            if not all(gen.get(f) is False for f in _USER_GENERATE_FLAGS):
                return True
        return False

    _flatten_detail_imports: list[tuple[str, str]] = []
    _flatten_non_detail_targets: list[str] = []
    _inline_flatten_targets: list[str] = []
    for _t in _flatten_non_m2o_targets:
        if _t.startswith('__') and _t[2:] in schema.get('definitions', {}):
            _bare = _t[2:]
            _flatten_detail_imports.append((_bare, _bare))
        elif _target_has_module(_t):
            _flatten_non_detail_targets.append(_t)
        else:
            _inline_flatten_targets.append(_t)

    # Build inline type declarations for embedded flatten targets. Field shape
    # mirrors the independent-entity convention (`parent_fields`): every
    # schema property plus `creator_id` so consumers can read audit info.
    _inline_flatten_types: list[dict] = []
    _seen_inline = set()
    for _t in _inline_flatten_targets:
        if _t in _seen_inline:
            continue
        _seen_inline.add(_t)
        _target_def = schema.get('definitions', {}).get(_t, {}) or {}
        _target_props = _target_def.get('properties', {}) or {}
        _fields = [FieldInfo(k, get_ts_type(v)) for k, v in _target_props.items()]
        if 'creator_id' not in _target_props:
            _fields.append(FieldInfo('creator_id', 'string | null'))
        _inline_flatten_types.append({'name': _t, 'fields': _fields})

    # Names of children whose type will be declared LOCALLY in this file (mirrors
    # the is_independent check the children loop below applies per child_raw).
    # This `is_independent`/`_is_indep` is a DIFFERENT axis from
    # build_context.py's own `is_independent` (cmd_1098 correction, which is
    # about whether a parent's form may add/edit/delete a child, gated on
    # the child's own new/edit/delete): this one is about whether the child
    # already has its own generated TYPE MODULE to import from, which is
    # true whenever the child has ANY x-generate flag at all (even
    # list/view-only) -- generate_types.py's extract_entities() only skips
    # generating a type module when EVERY core flag is False. Deliberately
    # left as bare `bool(x-generate)` (reviewed under cmd_1098, not
    # changed): a list/view-only child still gets its own type module, so
    # importing it (rather than redeclaring the shape inline) is still
    # correct regardless of new/edit/delete.
    # A self-referencing child (x-splittable FK back to itself) has its own
    # target name equal to its own child_name, and that target can leak into
    # child_rels_early/import_targets below once the child is non-list — computed
    # here, ahead of import_targets, so both the initial build and the loop's
    # own import_targets.append() can exclude it and avoid `import type {X}` +
    # `export type X = {...}` coexisting in the same file (TS2440).
    _locally_declared_child_names: set[str] = set()
    for _cr in children_raw:
        _cn = _cr['name']
        _cdef = _raw_def(_cn, schema)
        if not _cdef.get('properties'):
            continue
        _is_indep = (
            _cr.get('output_type') == 'list'
            and (_cr.get('relationship') or {}).get('type') != 'many-to-many'
            and bool(schema['definitions'].get(_cn, {}).get('x-generate'))
        )
        if not _is_indep:
            _locally_declared_child_names.add(_cn)

    # Import targets = union of parent + child + auto-create OTO nested rel targets + selector OTO + reverse OTO + flatten
    all_import_targets = _dedupe_ordered([
        *[r['target'] for r in relationship_targets],
        *[r['target'] for r in child_rels_early],
        *oto_child_rel_targets,
        *[r['target'] for r in _selector_oto_early],
        *[r['target'] for r in _reverse_oto_early],
        *_flatten_non_detail_targets,
    ])
    import_targets = [
        t for t in all_import_targets
        if t != model and t not in _locally_declared_child_names
    ]

    # XxxOption types — parent rels (including selector OTO) whose target is not the model (deduplicated)
    _seen_option_targets: set[str] = set()
    option_types = []
    for r in parent_rels:
        if r.target != model and r.target not in _seen_option_targets:
            _seen_option_targets.add(r.target)
            option_types.append(r)

    # Build child contexts, deduplicating type declarations
    children: list[ChildContext] = []
    declared_child_types: set[str] = set()

    for child_raw in children_raw:
        child_name = child_raw['name']
        child_def = _raw_def(child_name, schema)
        if not child_def.get('properties'):
            continue

        # Independent entity: a list child (not m2m) that has its own view
        # definition with x-generate. Its type is declared in its own
        # module — import it rather than redeclaring inline. Different axis
        # from build_context.py's own `is_independent` -- see the
        # `_locally_declared_child_names` comment above for why this one is
        # deliberately left as bare `bool(x-generate)` (reviewed, not
        # changed, under cmd_1098).
        is_independent = (
            child_raw.get('output_type') == 'list'
            and (child_raw.get('relationship') or {}).get('type') != 'many-to-many'
            and bool(schema['definitions'].get(child_name, {}).get('x-generate'))
        )
        if is_independent:
            if child_name not in import_targets and child_name != model:
                import_targets.append(child_name)

        # Respect field filtering from child's own view definition
        child_detail_def = schema['definitions'].get(child_name, {})
        child_fields_whitelist = (child_detail_def.get('x-generate') or {}).get('fields')
        filtered_child_props = filter_fields(child_def['properties'], child_fields_whitelist)

        child_fields = [FieldInfo(k, get_ts_type(v)) for k, v in filtered_child_props.items()]

        child_rels = [
            RelInfo(
                relation_name=r['prop_name'].removesuffix('_id'),
                target=r['target'],
                label_field=r.get('label_field', 'name'),
            )
            for r in get_parent_relationships(child_def)
        ]

        already_declared = is_independent or child_name in declared_child_types or child_name == model
        if not already_declared:
            declared_child_types.add(child_name)
            # When this child's type is declared inline, its FK targets are
            # referenced as types inside this file — they must be imported.
            # Exclude targets that are themselves locally-declared children
            # (including a self-referencing FK back to child_name) — those
            # get `declare_type=True` below, not an import (see
            # _locally_declared_child_names above; TS2440 otherwise).
            for rel in child_rels:
                if (
                    rel.target != model
                    and rel.target not in _locally_declared_child_names
                    and rel.target not in import_targets
                ):
                    import_targets.append(rel.target)

        children.append(ChildContext(
            name=child_name,
            property_name=child_raw['property_name'],
            output_type=child_raw.get('output_type'),
            fields=child_fields,
            relationships=child_rels,
            declare_type=not already_declared,
            write_only_narrowed=_target_has_write_only_fields(child_name, schema),
        ))

    # all_option_targets for FormUpsertProps: m2m + optional-FK-list + parent rels + embedded child rels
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
    # Exclude _locally_declared_child_names for the same reason import_targets
    # does above: a self-referencing child's own relation target (e.g.
    # goods_receipt_line's parent_line_id -> goods_receipt_line) is that
    # child's own name, not a genuine pickable "option target" -- without
    # this, FormUpsertProps grew a dead initial{Child}s/search{Child}Options
    # prop pair that nothing in the generated component ever uses (found via
    # subtask_1047g's own empirical fixture verification, a sibling of Bug B
    # sharing the same child_rels_early root cause but surfacing in
    # all_option_targets/FormUpsertProps instead of import_targets/types.ts).
    child_rel_targets = _dedupe_ordered(
        r['target'] for r in child_rels_early
        if r['target'] not in _locally_declared_child_names
    )
    all_option_targets = _dedupe_ordered([
        *m2m_targets,
        *optional_fk_list_targets,
        *[r.target for r in parent_rels],
        *child_rel_targets,
    ])

    # Auto-create OTO rels with nested children (for types + display)
    # Selector OTO rels are already handled via parent_rels above
    one_to_one_rels: list[OneToOneRelInfo] = []
    for oto in _auto_create_oto_early:
        oto_children: list[OneToOneChildInfo] = []
        for c in oto['children']:
            child_def = c['child_def']
            child_filtered = filter_fields(child_def.get('properties', {}), None)
            c_fields = [FieldInfo(k, get_ts_type(v)) for k, v in child_filtered.items()]
            c_rels = [
                RelInfo(
                    relation_name=r['prop_name'].removesuffix('_id'),
                    target=r['target'],
                    label_field=r.get('label_field', 'name'),
                )
                for r in c['child_rels']
                if r['target'] != oto['target']  # exclude back-ref to one-to-one parent
            ]
            oto_children.append(OneToOneChildInfo(
                property_name=c['property_name'],
                child_name=c['child_name'],
                fields=c_fields,
                relationships=c_rels,
            ))
        one_to_one_rels.append(OneToOneRelInfo(
            relation_name=oto['relation_name'],
            target=oto['target'],
            children=oto_children,
        ))

    # Reverse OTO rels for template rendering
    reverse_oto_rels = [
        ReverseOtoRelInfo(
            prop_name=r['prop_name'],
            relation_name=r.get('relation_name', r['prop_name']),
            target=r['target'],
            label_field=r['label_field'],
            label_field_is_date=r.get('label_field_is_date', False),
        )
        for r in _reverse_oto_early
    ]

    # Flatten rels for type generation (non-m2o ones need new optional fields in CheckupDetail)
    flatten_rels = [
        FlattenRelInfo(
            prop_name=r['prop_name'],
            relation_name=r.get('relation_name', r['prop_name']),
            target=r['target'],
            is_m2o=r['is_m2o'],
        )
        for r in _flatten_rels_raw
    ]

    # comment_has_mention (cmd_522): this entity has a bridge-based
    # (commentable one-to-one) or child comment thread AND the shared
    # `comment` model has ≥1 x-mention: true field. Mirrors build_context.py's
    # identical computation for getters.ts.jinja2/actions.ts.jinja2 — kept as
    # a separate calculation here since context.py is a fully independent
    # context builder (types.ts.jinja2 only) with no shared state.
    _has_commentable_oto = any(r.target == 'commentable' for r in one_to_one_rels)
    _has_comment_children = any(c.get('output_type') == 'comments' for c in children_raw)
    _comment_def = _raw_def('comment', schema)
    comment_has_mention = (_has_commentable_oto or _has_comment_children) and any(
        isinstance(fp, dict) and fp.get('x-mention') is True
        for fp in (_comment_def.get('properties') or {}).values()
    )

    # Custom view/edit components from x-custom-components config (entity-level, list).
    _xcc_list_raw = schema['definitions'].get(def_key, {}).get('x-custom-components') or []
    # x-version-of identity: the standard VersionHistory section (mirrors build_context.py).
    if 'x-custom-components' not in schema['definitions'].get(def_key, {}) and any(
        v['identity'] == def_key for v in version_of_entities(schema)
    ):
        _xcc_list_raw = [{'name': 'VersionHistory', 'target': ['view']}]
    if not isinstance(_xcc_list_raw, list):
        raise ValueError(
            f"x-custom-components on '{def_key}' must be a list of component objects; "
            f"got {type(_xcc_list_raw).__name__}"
        )
    entity_view_components: list[dict] = []
    entity_edit_components: list[dict] = []
    for _item in _xcc_list_raw:
        if not isinstance(_item, dict) or not _item.get('name'):
            continue
        _target = _item.get('target') or ['list']
        _entry = {'name': _item['name'], 'path': _item.get('path')}
        if 'view' in _target:
            entity_view_components.append(_entry)
        if 'edit' in _target:
            entity_edit_components.append(_entry)

    return EntityContext(
        parent=parent,
        model=model,
        import_targets=import_targets,
        parent_fields=parent_fields,
        parent_rels=parent_rels,
        option_types=option_types,
        children=children,
        form_view_fields=form_view_fields,
        all_option_targets=all_option_targets,
        one_to_one_rels=one_to_one_rels,
        reverse_oto_rels=reverse_oto_rels,
        flatten_rels=flatten_rels,
        flatten_detail_imports=_flatten_detail_imports,
        inline_flatten_types=_inline_flatten_types,
        entity_view_components=entity_view_components,
        entity_edit_components=entity_edit_components,
        reaction_value_type=_reaction_value_type,
        comment_has_mention=comment_has_mention,
        direct_attachment_rels=_direct_attachment_rels,
        attachment_type_ts=_attachment_type_ts,
    )
