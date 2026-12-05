"""
x-bridge children are part of their parents (Issue #1453).

An `x-bridge` child has no screens, routes or organization of its own. Each
parent listed in `x-bridge.parents` carries `<bridge>_id` (required, @unique);
its child rows hang off that bridge row and are read and written only through
the parent:

  - create: the bridge row is created with the children nested in it;
  - update: the parent's own bridge row is updated with deleteMany/update/create,
    so a row of another parent can never be reached;
  - read:   the parent getter includes `<bridge>.<children>` and returns the
    children at the top level, the bridge itself as `{ id }`;
  - delete: the parent's delete removes its bridge row (children cascade);
  - split:  each part gets a fresh, empty bridge row.

Run:
    cd code_generator && python3 -m pytest tests/test_bridge_fk_on_parent.py -v
"""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from build_context import build_context
from context import build_entity_context
from generate import split_fresh_bridges
from generate_types import extract_entities
from generators import service_context
from helpers.bridge_direction import (
    bridge_child_property,
    bridge_names,
    collect_parent_bridge_children,
    collect_parent_bridge_fk_props,
    get_bridge,
    iter_bridges,
)

_CUID = {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'}
_ALL_FALSE = {'list': False, 'view': False, 'new': False, 'edit': False, 'delete': False, 'api': False, 'test': False}
_ALL_TRUE = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True, 'api': True, 'test': True}


def _schema(parents=('work', 'scene'), splittable=None) -> dict:
    """A built (Stage-4) schema: bridge `memoable` holding `memos`, child `memo`
    (no x-generate, so a bare definition) and one view/raw pair per parent."""
    defs: dict = {
        '__memoable': {'type': 'object', 'required': ['id'], 'properties': {'id': _CUID}},
        'memoable': {
            'x-generate': _ALL_FALSE,
            'allOf': [
                {'$ref': '#/definitions/__memoable'},
                {'type': 'object', 'properties': {
                    'memos': {'type': 'array', 'items': {'$ref': '#/definitions/memo'}, 'x-parent-fk': ['memoable_id']},
                }},
            ],
        },
        'memo': {
            'type': 'object',
            'required': ['id', 'body', 'memoable_id'],
            'x-bridge': {'name': 'memoable', 'parents': list(parents)},
            'properties': {
                'id': _CUID,
                'body': {'type': 'string', 'minLength': 1},
                'memoable_id': _CUID,
            },
        },
    }
    for p in parents:
        raw = {
            'type': 'object',
            'required': ['id', 'name'],
            'properties': {'id': _CUID, 'name': {'type': 'string', 'minLength': 1}},
        }
        if p == splittable:
            raw['x-splittable'] = True
        defs[f'__{p}'] = raw
        defs[p] = {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': f'#/definitions/__{p}'}]}
    return {'definitions': defs}


def _entity(schema: dict, parent: str) -> dict:
    return next(e for e in extract_entities(schema) if e['parent'] == parent)


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(Path(__file__).parent.parent / 'templates'),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def _render(template: str, schema: dict, parent: str = 'work') -> str:
    ctx = build_context(_entity(schema, parent), schema)
    if template == 'service.ts.jinja2':
        ctx = {**ctx, **service_context(ctx, schema)}
    return _env().get_template(template).render(**ctx)


# ---------------------------------------------------------------------------
# Declaration helpers
# ---------------------------------------------------------------------------

def test_get_bridge_reads_name_and_parents():
    assert get_bridge(_schema()['definitions']['memo']) == {
        'name': 'memoable', 'fk': 'memoable_id', 'parents': ['work', 'scene'],
    }


def test_get_bridge_ignores_definitions_without_x_bridge():
    assert get_bridge({'properties': {}}) is None
    assert get_bridge({'x-bridge': ['legacy array form']}) is None


def test_iter_bridges_finds_bare_and_raw_declarations_once():
    schema = _schema()
    schema['definitions']['__memo'] = schema['definitions']['memo']
    assert [child for child, _ in iter_bridges(schema)] == ['memo']
    assert bridge_names(schema) == {'memoable'}


def test_bridge_child_property_is_the_bridge_array_of_the_child():
    assert bridge_child_property('memoable', 'memo', _schema()) == 'memos'
    assert bridge_child_property('memoable', 'other', _schema()) is None


def test_collect_parent_bridge_fk_props_only_for_listed_parents():
    schema = _schema()
    fk = collect_parent_bridge_fk_props('work', schema)['memoable_id']
    assert fk['x-relationship'] == {'type': 'one-to-one_bridge', 'target': 'memoable'}
    assert collect_parent_bridge_fk_props('memo', schema) == {}


def test_collect_parent_bridge_children_describes_the_path_through_the_bridge():
    [child] = collect_parent_bridge_children('scene', _schema())
    assert child['name'] == 'memo'
    assert child['property_name'] == 'memos'
    assert child['parent_fk'] == ['memoable_id']
    assert child['bridge_via'] == {'name': 'memoable', 'fk': 'memoable_id', 'relation': 'memoable'}


# ---------------------------------------------------------------------------
# Entities: the child has no pages, each parent embeds it
# ---------------------------------------------------------------------------

def test_child_is_not_a_generated_entity():
    assert 'memo' not in {e['parent'] for e in extract_entities(_schema())}


def test_each_parent_embeds_the_child():
    schema = _schema()
    for parent in ('work', 'scene'):
        assert [c['property_name'] for c in _entity(schema, parent)['children']] == ['memos']


def test_parent_writes_the_child_inline_without_its_bridge_column():
    schema = _schema()
    ctx = build_context(_entity(schema, 'work'), schema)
    [child] = [c for c in ctx['non_comment_ch'] if c['property_name'] == 'memos']
    assert child['nested_writable'] is True
    assert child['props_no_id'] == ['body']


def test_parent_detail_type_carries_the_children_and_a_bare_bridge():
    schema = _schema()
    types = build_entity_context(_entity(schema, 'work'), schema)
    assert [c.property_name for c in types.children] == ['memos']
    [bridge] = [r for r in types.one_to_one_rels if r.relation_name == 'memoable']
    assert bridge.children == []


# ---------------------------------------------------------------------------
# Service: create, update, delete
# ---------------------------------------------------------------------------

def test_create_makes_the_bridge_row_with_the_children_nested():
    out = _render('service.ts.jinja2', _schema())
    pre = out[out.index('const memoable = await tx.memoable.create({'):]
    pre = pre[:pre.index('});') + 3]
    assert 'memos: {' in pre and 'create: memosItems.map(' in pre
    assert 'memoable_id: memoable.id,' in out
    # The parent row itself never takes the children.
    created = out[out.index('const created = await tx.work.create({'):]
    assert 'memos:' not in created[:created.index('});')]


def test_update_writes_the_children_through_the_parents_own_bridge_row():
    out = _render('service.ts.jinja2', _schema())
    assert 'const _memosBridge = await tx.work.findUniqueOrThrow({ where: { id }, select: { memoable_id: true } });' in out
    upd = out[out.index('await tx.memoable.update({'):]
    upd = upd[:upd.index('    });') + 7]
    assert 'where: { id: _memosBridge.memoable_id },' in upd
    for part in ('deleteMany:', 'update: memosItems.filter(f => f.id)', 'create: memosItems.filter(f => !f.id)'):
        assert part in upd
    # Not mixed into the parent's own update data (Prisma refuses a relation write next to
    # the unchecked scalar columns).
    parent_upd = out[out.index('await tx.work.update({'):]
    assert 'memoable:' not in parent_upd[:parent_upd.index('    });')]


def test_stale_snapshot_reads_children_through_the_bridge():
    out = _render('service.ts.jinja2', _schema())
    assert 'memoable: { select: { memos: { select: { id: true } } } }' in out
    assert 'normalizeChildRefs(safeSnapshot.memos ?? (safeSnapshot.memoable as' in out


def test_delete_removes_the_bridge_row():
    schema = _schema()
    ctx = build_context(_entity(schema, 'work'), schema)
    assert [r['target'] for r in ctx['bridge_cleanup_rels']] == ['memoable']
    assert 'memoable_id' in ctx['bridge_pre_delete_select']
    assert 'tx.memoable.deleteMany' in _render('service.ts.jinja2', schema)


# ---------------------------------------------------------------------------
# Getter
# ---------------------------------------------------------------------------

def test_getter_includes_children_through_the_bridge_and_flattens_them():
    out = _render('getters_internal.ts.jinja2', _schema())
    assert 'memoable: { include: { memos: true } }' in out
    assert 'memos: work.memoable?.memos ?? [],' in out
    assert 'memoable: work.memoable ? { id: work.memoable.id } : null,' in out


# ---------------------------------------------------------------------------
# Split
# ---------------------------------------------------------------------------

def test_split_part_gets_a_fresh_row_for_every_one_to_one_bridge():
    schema = _schema(splittable='work')
    props = {
        'commentable_id': {**_CUID, 'x-relationship': {'type': 'one-to-one_bridge', 'target': 'commentable'}},
        'approvable_id': {**_CUID, 'x-relationship': {'type': 'one-to-one_bridge', 'target': 'approvable'}},
        'name': {'type': 'string'},
    }
    assert split_fresh_bridges('work', props, schema, None) == [
        {'fk': 'commentable_id', 'target': 'commentable', 'var': '_childBridge_commentable_id'},
        {'fk': 'memoable_id', 'target': 'memoable', 'var': '_childBridge_memoable_id'},
    ]


def test_split_route_creates_and_links_the_fresh_rows():
    out = _env().get_template('split_action_route.ts.jinja2').render(
        entity_name='work', pascal='Work', def_key='work', status_split_value='split',
        status_rejected_value='rejected', has_approvable=False, has_submit_on=False,
        approval_create_block='', has_quantity_check=False, quantity_field=None,
        per_part_required=[], parent_field=None, split_result_field=None, inherited_fields=['name'],
        has_inventory_bridge=False, split_reserves_inventory=False, per_part_required_mandatory=[],
        fresh_bridges=split_fresh_bridges('work', {}, _schema(splittable='work'), None),
    )
    assert 'const _childBridge_memoable_id = await tx.memoable.create({ data: {} });' in out
    assert 'memoable_id: _childBridge_memoable_id.id,' in out


def test_custom_component_on_the_bridge_array_reaches_every_parent():
    schema = _schema()
    memos = schema['definitions']['memoable']['allOf'][1]['properties']['memos']
    memos['x-custom-component'] = {'target': ['upsert']}
    for parent in ('work', 'scene'):
        [child] = collect_parent_bridge_children(parent, schema)
        assert child['custom_component'] == {'target': ['upsert']}


# ---------------------------------------------------------------------------
# Global search
# ---------------------------------------------------------------------------

def test_global_search_joins_bridge_children_through_the_bridge_column():
    from generate import search_child_join_on
    [child] = _entity(_schema(), 'work')['children']
    assert search_child_join_on(child, 'work') == 'child.memoable_id = parent.memoable_id'
    assert search_child_join_on({'name': 'line'}, 'work') == 'child.work_id = parent.id'


def test_search_template_returns_the_parent_id_and_uses_the_join():
    src = (Path(__file__).parent.parent / 'templates' / 'search_helpers.ts.jinja2').read_text()
    assert 'parent.id::text AS id,' in src
    assert 'parent ON {{ child.join_on }}' in src


# ---------------------------------------------------------------------------
# Cypress populate helper (Issue #1469)
# ---------------------------------------------------------------------------

def _populate_child_helper(schema: dict, parent: str) -> str:
    import re

    from generators_test import helper_context
    from helpers.naming import to_camel_case, to_pascal_case

    env = _env()
    env.filters['pascal_case'] = to_pascal_case
    env.filters['camel_case'] = to_camel_case
    config = {**_ALL_TRUE, 'api': False, 'fields': None}
    ctx = helper_context(parent, _entity(schema, parent)['children'], schema, parent, parent, config)
    text = env.get_template('test_helper.ts.jinja2').render(**ctx)
    name = f'populate{to_pascal_case(parent)}MemoData'
    start = text.index(f'export async function {name}(')
    rest = text[start + 1:]
    nxt = re.search(r'\nexport (async )?(function|const) ', rest)
    return text[start:start + 1 + (nxt.start() if nxt else len(rest))]


def test_populate_child_helper_writes_rows_under_the_parents_own_bridge_row():
    for parent in ('work', 'scene'):
        body = _populate_child_helper(_schema(), parent)
        assert (
            f'prisma.{parent}.findUniqueOrThrow({{ where: {{ id: parentId }}, '
            'select: { memoable_id: true } })'
        ) in body, body
        assert 'memoable_id: parentRow.memoable_id,' in body, body


def test_populate_child_helper_writes_no_parent_column_and_no_fresh_bridge_row():
    body = _populate_child_helper(_schema(), 'work')
    # The child has no `work_id` column, and a new bridge row would orphan the rows.
    assert 'work_id' not in body, body
    assert 'prisma.memoable.create' not in body, body
    data = body[body.index('prisma.memo.create('):body.index('records.push')]
    assert data.count('memoable_id:') == 1, data
