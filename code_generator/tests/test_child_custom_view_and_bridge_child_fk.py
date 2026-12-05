"""
A child array drawn by hand-written components on the view page (Issue #1465), and an
x-bridge child with a foreign key of its own (Issue #1466).

#1465: `x-custom-component` with a `view` target on a child array property (an embedded
one-to-many child, or the bridge's array property of an x-bridge child) makes the parent's
FormView draw `components/<parent>/<prop>_view.tsx` instead of the generated read-only grid.

#1466: an x-bridge child whose own foreign key is declared with `x-relationship` and a `$ref`
relation property generates code that compiles for every parent:
  1. the child's type declares the relation once: build_user_schema drops the `$ref` entry of a
     standalone entity next to its own FK column with `x-relationship`, which already yields the
     relation (otherwise it was a second, untyped column of the child everywhere: type, grid
     column, required row field, Prisma write);
  2. the parent form declares the FK column's option source whenever it passes it, also when a
     hand-written component replaces the child grid;
  3. the delete reachability check reads the child rows through the parent's bridge row.

The fixture `code_generator/tests/fixtures/security_matrix_e2e_gate/` builds and type-checks the
same shapes in a whole app (sx_memo, sx_placement, sx_contact).

Run:
    cd code_generator && python3 -m pytest tests/test_child_custom_view_and_bridge_child_fk.py -v
"""
from dataclasses import asdict
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

from build_context import build_context
from context import build_entity_context
from generate_types import _make_env, extract_entities
from generators import form_upsert_context, form_view_context, service_context
from validate import SchemaValidationError, validate_schema

_CUID = {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'}
_ALL_FALSE = {'list': False, 'view': False, 'new': False, 'edit': False, 'delete': False, 'api': False, 'test': False}
_ALL_TRUE = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True, 'api': True, 'test': True}


def _bridge_schema(custom: dict | None = None) -> dict:
    """Bridge `placementable` holding `placements`; child `placement` (x-bridge, parents work and
    scene) with its own required FK `step_id` to the organization-scoped entity `step` (the shape
    of Issue #1466, as build_user_schema hands it on: the `step` relation entry is dropped, see
    test_standalone_child_drops_the_relation_entry_its_fk_gives)."""
    placements = {'type': 'array', 'items': {'$ref': '#/definitions/placement'}, 'x-parent-fk': ['placementable_id']}
    if custom is not None:
        placements['x-custom-component'] = custom
    defs: dict = {
        '__placementable': {'type': 'object', 'required': ['id'], 'properties': {'id': _CUID}},
        'placementable': {
            'x-generate': _ALL_FALSE,
            'allOf': [
                {'$ref': '#/definitions/__placementable'},
                {'type': 'object', 'properties': {'placements': placements}},
            ],
        },
        'placement': {
            'type': 'object',
            'required': ['id', 'step_no', 'placementable_id', 'step_id'],
            'x-bridge': {'name': 'placementable', 'parents': ['work', 'scene']},
            'properties': {
                'id': _CUID,
                'placementable_id': _CUID,
                'step_no': {'type': 'integer', 'minimum': 1},
                'step_id': {**_CUID, 'x-relationship': {'type': 'many-to-one', 'target': 'step', 'labelField': 'name'}},
            },
        },
        '__step': {
            'type': 'object',
            'required': ['id', 'name', 'organization_id'],
            'properties': {
                'id': _CUID,
                'name': {'type': 'string', 'minLength': 1},
                'organization_id': {**_CUID, 'x-relationship': {'type': 'many-to-one', 'target': 'organization', 'labelField': 'name'}},
            },
        },
        'step': {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': '#/definitions/__step'}]},
        '__organization': {'type': 'object', 'required': ['id', 'name'], 'properties': {'id': _CUID, 'name': {'type': 'string'}}},
        'organization': {'x-generate': _ALL_FALSE, 'allOf': [{'$ref': '#/definitions/__organization'}]},
    }
    for p in ('work', 'scene'):
        defs[f'__{p}'] = {
            'type': 'object',
            'required': ['id', 'name'],
            'properties': {'id': _CUID, 'name': {'type': 'string', 'minLength': 1}},
        }
        defs[p] = {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': f'#/definitions/__{p}'}]}
    return {'definitions': defs}


def _plain_schema(custom: dict | None) -> dict:
    """Parent `board` embedding the one-to-many child `widget` (an editable grid)."""
    widgets = {'type': 'array', 'items': {'$ref': '#/definitions/widget'}}
    if custom is not None:
        widgets['x-custom-component'] = custom
    return {
        'definitions': {
            '__board': {
                'type': 'object',
                'required': ['id', 'name'],
                'properties': {'id': _CUID, 'name': {'type': 'string', 'minLength': 1}},
            },
            'board': {
                'x-generate': _ALL_TRUE,
                'allOf': [{'$ref': '#/definitions/__board'}, {'type': 'object', 'properties': {'widgets': widgets}}],
            },
            'widget': {
                'type': 'object',
                'required': ['id', 'label', 'board_id'],
                'properties': {'id': _CUID, 'label': {'type': 'string'}, 'board_id': _CUID},
            },
        }
    }


def _entity(schema: dict, parent: str) -> dict:
    return next(e for e in extract_entities(schema) if e['parent'] == parent)


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(Path(__file__).parent.parent / 'templates'),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def _form_view(schema: dict, parent: str) -> tuple[dict, str]:
    ctx = build_context(_entity(schema, parent), schema)
    fv = {**ctx, **form_view_context(ctx, schema)}
    return fv, _env().get_template('form_view.tsx.jinja2').render(**fv)


# ---------------------------------------------------------------------------
# Issue #1465: a `view` target on a child array property
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('parent', ['work', 'scene'])
def test_bridge_child_view_target_replaces_the_view_grid_of_every_parent(parent):
    fv, out = _form_view(_bridge_schema({'target': ['upsert', 'view']}), parent)
    assert 'FieldsViewGrid' not in out
    assert "import PlacementsView from './placements_view';" in out
    assert '<PlacementsView\n        fields={src.placements}\n        columns={placementsColumns}\n' in out
    assert "title={tf('placements')}" in out
    # The columns the component receives come from the generated column hook, as on the edit form.
    assert 'const placementsColumns: GridColDef[] = usePlacementsColumns(false);' in out
    assert fv['has_generated_view_grid'] is False


def test_plain_child_view_target_replaces_the_view_grid():
    _, out = _form_view(_plain_schema({'target': ['upsert', 'view']}), 'board')
    assert 'FieldsViewGrid' not in out
    assert "import WidgetsView from './widgets_view';" in out
    assert '<WidgetsView' in out


def test_view_target_alone_keeps_the_generated_grid_on_the_edit_form():
    schema = _plain_schema({'target': ['view']})
    _, out = _form_view(schema, 'board')
    assert '<WidgetsView' in out and 'FieldsViewGrid' not in out
    upsert = form_upsert_context(build_context(_entity(schema, 'board'), schema), schema)
    assert 'FieldsDataGrid' in upsert['child_grid_components']
    assert not upsert['custom_upsert_imports']


@pytest.mark.parametrize('custom', [None, {'target': ['upsert']}])
def test_without_a_view_target_the_view_page_draws_the_generated_grid(custom):
    fv, out = _form_view(_plain_schema(custom), 'board')
    assert "import FieldsViewGrid from '@/components/_standard/FieldsViewGrid';" in out
    assert '<FieldsViewGrid fields={src.widgets} columns={widgetsColumns} />' in out
    assert 'WidgetsView' not in out
    assert fv['has_generated_view_grid'] is True


# ---------------------------------------------------------------------------
# Issue #1466: an x-bridge child with a foreign key of its own
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('parent', ['work', 'scene'])
def test_child_type_declares_the_relation_once(parent):
    schema = _bridge_schema()
    types = build_entity_context(_entity(schema, parent), schema)
    [child] = [c for c in types.children if c.property_name == 'placements']
    assert [f.name for f in child.fields] == ['id', 'placementable_id', 'step_no', 'step_id']
    assert [r.relation_name for r in child.relationships] == ['step']
    out = _make_env().get_template('types.ts.jinja2').render(**asdict(types))
    block = out[out.index('export type Placement = {'):]
    block = block[:block.index('};')]
    assert block.count('  step:') == 0 and block.count('  step?:') == 1
    assert '  step?: Step | null;' in block


_PRISMA = """
model step {
  id String @id @default(cuid())
  name String
  placements placement[]
  @@index([name])
}

model placement {
  id String @id @default(cuid())
  step_no Int
  step_id String
  step step @relation(fields: [step_id], references: [id])
  backup_step_id String?
  backup_step step? @relation("Backup", fields: [backup_step_id], references: [id])
  @@index([step_id])
  @@index([backup_step_id])
}
"""


def test_standalone_child_drops_the_relation_entry_its_fk_gives(tmp_path):
    from build_user_schema import build_intermediate_schema
    from schema_deriver import parse_prisma_schema
    path = tmp_path / 'schema.prisma'
    path.write_text(_PRISMA.replace('placements placement[]', 'placements placement[]\n  backups placement[] @relation("Backup")'))
    user_schema = {'definitions': {
        'step': {'x-generate': _ALL_TRUE, 'properties': {'name': {}}},
        'placement': {
            'properties': {
                'step_no': {},
                'step_id': {'x-relationship': {'labelField': 'name'}},
                'step': {'$ref': '#/definitions/step'},
                # A relation entry alone: its FK column is auto-inferred (§2), so the same applies.
                'backup_step': {'$ref': '#/definitions/step'},
            },
        },
    }}
    placement = build_intermediate_schema(user_schema, parse_prisma_schema(path))['definitions']['placement']
    assert 'step' not in placement['properties']
    assert 'step' not in placement['required'] and 'step_id' in placement['required']
    user_schema['definitions']['placement']['required'] = ['step']
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')  # the redundant-required warning of build_user_schema
        placement = build_intermediate_schema(user_schema, parse_prisma_schema(path))['definitions']['placement']
    assert 'step' not in placement['required']
    assert placement['properties']['step_id']['x-relationship']['target'] == 'step'
    assert 'backup_step' not in placement['properties']
    assert placement['properties']['backup_step_id']['x-relationship']['target'] == 'step'


@pytest.mark.parametrize('custom', [None, {'target': ['upsert']}, {'target': ['upsert', 'view']}])
def test_parent_form_declares_the_fk_column_config_it_passes(custom):
    schema = _bridge_schema(custom)
    for parent in ('work', 'scene'):
        ctx = form_upsert_context(build_context(_entity(schema, parent), schema), schema)
        assert 'const placementsColumns = usePlacementsColumns(true, stepIdConfig);' in ctx['child_grid_setup']
        assert 'const stepIdConfig = useMemo<EntityAutocompleteCellConfig>(' in ctx['child_entity_rel_opt']


@pytest.mark.parametrize('parent', ['work', 'scene'])
def test_delete_check_reads_the_children_through_the_bridge(parent):
    schema = _bridge_schema({'target': ['upsert']})
    ctx = build_context(_entity(schema, parent), schema)
    ctx = {**ctx, **service_context(ctx, schema)}
    out = _env().get_template('service.ts.jinja2').render(**ctx)
    fn = out[out.index(f'export async function assertDeleteReferencesReachable{parent.capitalize()}('):]
    fn = fn[:fn.index('\n}\n')]
    assert 'placementable: { select: { placements: { select: { step_id: true, } } } }' in fn
    assert '..._row.placementable.placements.flatMap((_c) => [' in fn
    assert "{ model: 'step', id: _c.step_id," in fn
    # Not as a relation of the parent model, which it is not.
    assert 'select: { placements:' not in fn.replace('placementable: { select: { placements:', '')
    assert '_row.placements' not in fn


def test_delete_check_of_a_plain_child_is_unchanged():
    from build_context import _child_fk_delete_checks
    [entry] = _child_fk_delete_checks([{
        'property_name': 'lines', 'use_connect': False,
        'fk_write_checks': [{'prop': 'account_id', 'target': 'account', 'self_only': False}],
    }])
    assert entry['select'] == 'lines: { select: { account_id: true, } }'
    assert entry['path'] == '.lines'


# ---------------------------------------------------------------------------
# validate.py: the key on a child array property fails closed where it has no effect
# ---------------------------------------------------------------------------

def _validation_errors(schema: dict) -> str:
    try:
        validate_schema(schema)
    except SchemaValidationError as e:
        return str(e)
    return ''


@pytest.mark.parametrize('custom', [{'target': ['upsert']}, {'target': ['view']}, {'target': ['upsert', 'view']}])
def test_grid_child_accepts_upsert_and_view(custom):
    assert 'x-custom-component' not in _validation_errors(_plain_schema(custom))
    assert 'x-custom-component' not in _validation_errors(_bridge_schema(custom))


@pytest.mark.parametrize('target', [[], ['edit'], 'view', ['upsert', 'list']])
def test_child_array_refuses_an_unknown_target(target):
    errors = _validation_errors(_plain_schema({'target': target}))
    assert "property 'widgets': x-custom-component on a child array property takes `target`" in errors


@pytest.mark.parametrize('output_type', ['list', 'comments'])
def test_child_array_without_a_grid_refuses_the_key(output_type):
    schema = _plain_schema({'target': ['view']})
    schema['definitions']['board']['allOf'][1]['properties']['widgets']['x-outputType'] = output_type
    errors = _validation_errors(schema)
    assert f"an `x-outputType: {output_type}` child has no grid" in errors
