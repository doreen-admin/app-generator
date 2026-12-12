"""
A scalar field with `x-custom-component` (target `view`) whose name has an underscore (Issue #1503).

The view page passes the record's own field to the hand-written component: `src.cleared_layout`, the
name the record type declares. It used to pass the camelCase local-variable name the upsert form uses
for its state (`src.clearedLayout`), which does not exist on the record (TS2551).

Run:
    cd code_generator && python3 -m pytest tests/test_form_view_custom_component_snake_case.py -v
"""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from build_context import build_context
from generate_types import extract_entities
from generators import form_upsert_context, form_view_context

_CUID = {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'}
_ALL_TRUE = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True, 'api': True, 'test': True}


def _schema() -> dict:
    return {
        'definitions': {
            '__stage_progress': {
                'type': 'object',
                'required': ['id', 'name'],
                'properties': {
                    'id': _CUID,
                    'name': {'type': 'string', 'minLength': 1},
                    'cleared_layout': {
                        'type': ['string', 'null'],
                        'x-custom-component': {'target': ['upsert', 'view']},
                    },
                },
            },
            'stage_progress': {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': '#/definitions/__stage_progress'}]},
        }
    }


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(Path(__file__).parent.parent / 'templates'),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def _ctx() -> dict:
    schema = _schema()
    entity = next(e for e in extract_entities(schema) if e['parent'] == 'stage_progress')
    return build_context(entity, schema), schema


def test_view_passes_the_record_field_by_its_schema_name():
    ctx, schema = _ctx()
    fv = {**ctx, **form_view_context(ctx, schema)}
    out = _env().get_template('form_view.tsx.jinja2').render(**fv)
    assert '<ClearedLayout value={src.cleared_layout} />' in out
    assert 'src.clearedLayout' not in out
    assert "import ClearedLayout from './cleared_layout';" in out


def test_upsert_reads_the_same_record_field():
    ctx, schema = _ctx()
    fu = {**ctx, **form_upsert_context(ctx, schema)}
    out = _env().get_template('form_upsert.tsx.jinja2').render(**fu)
    assert 'src.cleared_layout' in out
    assert 'src.clearedLayout' not in out
