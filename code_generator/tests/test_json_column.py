"""
Issue #907: a Prisma `Json` column (dashboard_widget.filter_conditions) passes through the generator.

schema_deriver maps it to `type: object` with the `_prisma_json_type` marker (tests/test_schema_deriver.py). The
generator then must not treat it as a string or a number anywhere a value is written or shown:

- an embedded child grid shows it as JSON text and never edits it in a cell (a cell editor would write a string);
- a new child row starts with the column's default as a JSON literal (`[]`), never `null` for a non-null column,
  which Prisma refuses;
- OpenAPI describes it without the nominal `type: object` (the value may be an array).
"""
import re

from build_context import build_context
from generators import column_def_context, form_upsert_context
from generators_openapi import _clean_field_schema

JSON_LIST = {'type': 'object', '_prisma_json_type': True, 'default': []}
JSON_NULLABLE = {'type': ['object', 'null'], '_prisma_json_type': True}


def _schema() -> dict:
    return {
        'definitions': {
            'board': {'type': 'object', 'required': ['id'], 'properties': {'id': {'type': 'string'}}},
            'board_item': {
                'type': 'object',
                'required': ['id', 'board_id'],
                'properties': {
                    'id': {'type': 'string'},
                    'board_id': {'type': 'string'},
                    'name': {'type': 'string'},
                    'conditions': JSON_LIST,
                    'extra': JSON_NULLABLE,
                },
            },
        },
    }


def _context() -> dict:
    entity = {
        'parent': 'board', 'model': 'board', 'definition_key': 'board',
        'children': [{'name': 'board_item', 'property_name': 'items', 'output_type': None, 'file_type': None,
                      'relationship': None}],
        'generate_config': {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True,
                            'api': False, 'test': False, 'fields': None},
    }
    return build_context(entity, _schema())


def _column(fn_code: str, field: str) -> str:
    match = re.search(r"\{ field: '" + field + r"'.*?\},\n", fn_code, re.S)
    assert match, f'no column for {field}'
    return match.group(0)


def test_json_column_is_shown_as_json_text_and_never_edited_in_a_cell():
    fn_code = column_def_context(_context(), _schema())['column_children'][0]['fn_code']
    column = _column(fn_code, 'conditions')
    assert 'editable: false' in column
    assert "JSON.stringify(value)" in column
    # A plain string column stays editable.
    assert 'editable: editable' in _column(fn_code, 'name')


def test_new_child_row_starts_with_the_json_default_literal():
    upsert = form_upsert_context(_context(), _schema())
    code = '\n'.join(str(v) for v in upsert.values() if isinstance(v, str))
    assert re.search(r'^\s*conditions: \[\],$', code, re.M), 'default [] expected for the non-null Json column'
    assert re.search(r'^\s*extra: null,$', code, re.M), 'a nullable Json column without default starts as null'


def test_openapi_describes_a_json_column_without_the_nominal_object_type():
    assert _clean_field_schema(JSON_LIST) == {'default': [], 'description': 'Any JSON value.'}
    assert _clean_field_schema({**JSON_LIST, 'description': 'Filter conditions.'})['description'] == 'Filter conditions.'
    # Other fields keep their type.
    assert _clean_field_schema({'type': 'string'}) == {'type': 'string'}
