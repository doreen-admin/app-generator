"""
Issue #1492: a top-level property drawn by a hand-written component (`x-custom-component` with an
`upsert` target) gets no generated input, so the generated UI spec cannot find it by its label.

- An optional such property is left out of every fill / clear / check command of the UI spec and
  out of the test helper's populated rows (the column keeps its database default).
- A required one is still filled and checked by its label (the component must draw a labelled
  input for it); so is the primary display field.
- The API spec is unchanged: it sends the value in the request body.
"""
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generators_test import (  # noqa: E402
    _custom_component_ui_skip_names,
    api_spec_context,
    helper_context,
    spec_context,
)
from helpers.naming import to_camel_case, to_pascal_case  # noqa: E402

CFG = {
    'list': True, 'view': True, 'new': True, 'edit': True,
    'delete': True, 'api': True, 'test': True, 'fields': None,
}
UPSERT_VIEW = {'target': ['upsert', 'view']}


def _schema(layout_required: bool = False, layout_cc: dict | None = UPSERT_VIEW) -> dict:
    layout = {'type': 'string', 'default': '{}'}
    if layout_cc is not None:
        layout['x-custom-component'] = layout_cc
    required = ['id', 'name'] + (['layout'] if layout_required else [])
    return {'definitions': {
        'board_page': {
            'type': 'object',
            'required': required,
            'properties': {
                'id': {'type': 'string'},
                'name': {'type': 'string'},
                'note': {'type': ['string', 'null']},
                'layout': layout,
            },
            'x-display': {'table': [{'name': {'primary': True}}, {'note': {}}]},
        },
    }}


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates')),
        trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True,
    )
    env.filters['pascal_case'] = to_pascal_case
    env.filters['camel_case'] = to_camel_case
    return env


def _spec(schema: dict) -> str:
    ctx = spec_context('board_page', [], schema, 'board_page', 'board_page', CFG)
    return _env().get_template('test_spec.cy.ts.jinja2').render(**ctx)


def _helper_ctx(schema: dict) -> dict:
    return helper_context('board_page', [], schema, 'board_page', 'board_page', CFG)


def test_optional_custom_component_field_is_not_touched_by_the_ui_spec():
    text = _spec(_schema())
    assert "'Layout'" not in text, text
    # The other optional field is still filled, cleared and checked.
    assert "cy.fillField('Note'" in text, text
    assert "cy.clearField('Note')" in text, text
    assert "cy.checkField('Note'" in text, text


def test_without_the_custom_component_the_field_is_filled_as_before():
    text = _spec(_schema(layout_cc=None))
    assert "cy.fillField('Layout'" in text, text
    assert "cy.checkField('Layout'" in text, text


def test_a_view_only_custom_component_still_has_a_generated_input():
    """target [view]: the form draws a generated input, so the spec keeps filling it."""
    text = _spec(_schema(layout_cc={'target': ['view']}))
    assert "cy.fillField('Layout'" in text, text


def test_required_custom_component_field_is_still_filled_by_its_label():
    text = _spec(_schema(layout_required=True))
    assert "cy.fillField('Layout'" in text, text


def test_helper_leaves_the_optional_field_at_its_database_default():
    ctx = _helper_ctx(_schema())
    assert 'layout' not in {f['prop_name'] for f in ctx['all_fields_prisma']}
    assert 'note' in {f['prop_name'] for f in ctx['all_fields_prisma']}
    text = _env().get_template('test_helper.ts.jinja2').render(**ctx)
    assert 'Test Layout' not in text, text


def test_helper_keeps_a_required_custom_component_field():
    ctx = _helper_ctx(_schema(layout_required=True))
    assert 'layout' in {f['prop_name'] for f in ctx['all_fields_prisma']}


def test_api_spec_still_sends_the_field():
    ctx = api_spec_context('board_page', [], _schema(), 'board_page', 'board_page', CFG)
    text = _env().get_template('test_api_spec.cy.ts.jinja2').render(**ctx)
    assert 'layout:' in text, text


def test_skip_set_leaves_out_required_primary_and_array_properties():
    model_def = {
        'required': ['id', 'title', 'req'],
        'properties': {
            'id': {'type': 'string'},
            'title': {'type': 'string', 'x-custom-component': UPSERT_VIEW},
            'req': {'type': 'string', 'x-custom-component': UPSERT_VIEW},
            'opt': {'type': 'string', 'x-custom-component': {'target': ['upsert']}},
            'rows': {'type': 'array', 'items': {'$ref': '#/definitions/row'},
                     'x-custom-component': {'target': ['upsert']}},
        },
        'x-display': {'table': [{'title': {'primary': True}}]},
    }
    assert _custom_component_ui_skip_names(model_def) == {'opt'}
