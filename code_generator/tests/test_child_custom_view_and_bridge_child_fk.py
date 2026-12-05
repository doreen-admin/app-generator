"""
A child array drawn by hand-written components on the view page (Issue #1465).

`x-custom-component` with a `view` target on a child array property (an embedded
one-to-many child, or the bridge's array property of an x-bridge child) makes the parent's
FormView draw `components/<parent>/<prop>_view.tsx` instead of the generated read-only grid.

Run:
    cd code_generator && python3 -m pytest tests/test_child_custom_view_and_bridge_child_fk.py -v
"""
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

from build_context import build_context
from generate_types import extract_entities
from generators import form_upsert_context, form_view_context
from validate import SchemaValidationError, validate_schema

_CUID = {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'}
_ALL_FALSE = {'list': False, 'view': False, 'new': False, 'edit': False, 'delete': False, 'api': False, 'test': False}
_ALL_TRUE = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True, 'api': True, 'test': True}


def _bridge_schema(custom: dict | None = None) -> dict:
    """Bridge `placementable` holding `placements`; child `placement` (x-bridge, parents work and
    scene) with its own required FK `step_id` to the organization-scoped entity `step`."""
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
