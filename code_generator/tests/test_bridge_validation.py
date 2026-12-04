"""
x-bridge validation (validate.py section 6, schema-yaml-configuration.md §7.6).

An x-bridge child is part of each listed parent: no screens or routes of its
own, no organization, a plain `<bridge>_id` column, and it is reached only
through its bridge, an internal definition whose array property holds the child.

Run:
    cd code_generator && python -m pytest tests/test_bridge_validation.py -v
"""
import copy

import pytest

from validate import SchemaValidationError, validate_schema

_CUID = {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'}
_ALL_FALSE = {'list': False, 'view': False, 'new': False, 'edit': False, 'delete': False, 'api': False, 'test': False}
_ALL_TRUE = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True, 'api': True, 'test': True}


def _schema() -> dict:
    """A valid built schema: bridge `memoable` (memos), child `memo`, parents `work` and `scene`."""
    defs = {
        '__memoable': {'type': 'object', 'required': ['id'], 'properties': {'id': _CUID}},
        'memoable': {
            'x-generate': _ALL_FALSE,
            'allOf': [
                {'$ref': '#/definitions/__memoable'},
                {'type': 'object', 'properties': {'memos': {'type': 'array', 'items': {'$ref': '#/definitions/memo'}}}},
            ],
        },
        'memo': {
            'type': 'object',
            'required': ['id', 'body', 'memoable_id'],
            'x-bridge': {'name': 'memoable', 'parents': ['work', 'scene']},
            'properties': {'id': _CUID, 'body': {'type': 'string'}, 'memoable_id': _CUID},
        },
    }
    for p in ('work', 'scene'):
        defs[f'__{p}'] = {
            'type': 'object',
            'required': ['id', 'name'],
            'x-display': {'table': [{'name': {'primary': True}}]},
            'properties': {'id': _CUID, 'name': {'type': 'string'}},
        }
        defs[p] = {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': f'#/definitions/__{p}'}]}
    return {'definitions': defs}


def _errors(schema: dict) -> str:
    with pytest.raises(SchemaValidationError) as exc:
        validate_schema(schema)
    return str(exc.value)


def test_valid_bridge_child_passes():
    validate_schema(_schema())


def test_schema_without_x_bridge_passes():
    schema = _schema()
    del schema['definitions']['memo']['x-bridge']
    validate_schema(schema)


def test_x_bridge_must_be_a_mapping():
    schema = _schema()
    schema['definitions']['memo']['x-bridge'] = 'memoable'
    assert "x-bridge must be a mapping" in _errors(schema)


def test_name_is_required():
    schema = _schema()
    del schema['definitions']['memo']['x-bridge']['name']
    assert "x-bridge requires 'name'" in _errors(schema)


def test_unknown_keys_are_rejected():
    schema = _schema()
    schema['definitions']['memo']['x-bridge']['labelField'] = 'name'
    assert "unknown x-bridge keys ['labelField']" in _errors(schema)


@pytest.mark.parametrize('parents', [None, [], 'work'])
def test_parents_must_be_a_non_empty_list(parents):
    schema = _schema()
    schema['definitions']['memo']['x-bridge']['parents'] = parents
    assert "'parents' must be a non-empty list" in _errors(schema)


def test_parent_must_exist():
    schema = _schema()
    schema['definitions']['memo']['x-bridge']['parents'] = ['work', 'nowhere']
    assert "parents[1] 'nowhere' not found in definitions" in _errors(schema)


def test_parent_must_not_be_the_child():
    schema = _schema()
    schema['definitions']['memo']['x-bridge']['parents'] = ['memo']
    assert "parents[0] is the child itself" in _errors(schema)


def test_bridge_definition_must_exist():
    schema = _schema()
    del schema['definitions']['memoable']
    del schema['definitions']['__memoable']
    assert "x-bridge name 'memoable' not found in definitions" in _errors(schema)


def test_bridge_definition_must_hold_the_child_array():
    schema = _schema()
    schema['definitions']['memoable']['allOf'] = [{'$ref': '#/definitions/__memoable'}]
    assert "has no array property whose items are 'memo'" in _errors(schema)


def test_bridge_definition_must_be_internal():
    schema = _schema()
    schema['definitions']['memoable']['x-generate'] = {**_ALL_FALSE, 'list': True}
    assert "must set x-generate list/view/new/edit/delete/api all false" in _errors(schema)


def test_one_bridge_holds_one_child_entity():
    schema = _schema()
    other = copy.deepcopy(schema['definitions']['memo'])
    schema['definitions']['note'] = other
    assert "is already the bridge of 'memo'" in _errors(schema)


def test_child_has_no_screens_or_routes():
    schema = _schema()
    schema['definitions']['memo']['x-generate'] = {**_ALL_FALSE, 'list': True}
    assert "an x-bridge child has no screens or routes of its own" in _errors(schema)


def test_child_with_x_generate_all_false_passes():
    schema = _schema()
    schema['definitions']['memo']['x-generate'] = dict(_ALL_FALSE)
    validate_schema(schema)


def test_child_has_no_organization():
    schema = _schema()
    schema['definitions']['memo']['properties']['organization_id'] = {
        **_CUID, 'x-relationship': {'type': 'many-to-one', 'target': 'organization'},
    }
    assert "an x-bridge child has no organization" in _errors(schema)


def test_child_needs_the_bridge_column():
    schema = _schema()
    del schema['definitions']['memo']['properties']['memoable_id']
    schema['definitions']['memo']['required'].remove('memoable_id')
    assert "needs the column 'memoable_id'" in _errors(schema)


def test_bridge_column_is_not_a_chosen_relation():
    schema = _schema()
    schema['definitions']['memo']['properties']['memoable_id'] = {
        **_CUID, 'x-relationship': {'type': 'many-to-one', 'target': 'memoable'},
    }
    assert "'memoable_id' must not carry x-relationship" in _errors(schema)


def test_child_is_reached_only_through_its_bridge():
    schema = _schema()
    schema['definitions']['__work']['properties']['memos'] = {
        'type': 'array', 'items': {'$ref': '#/definitions/memo'},
    }
    assert "'memo' is an x-bridge child, reached only through its bridge 'memoable'" in _errors(schema)


def test_stage4_raw_declaration_is_validated_the_same_way():
    schema = _schema()
    defs = schema['definitions']
    defs['__memo'] = defs.pop('memo')
    defs['memoable']['allOf'][1]['properties']['memos']['items']['$ref'] = '#/definitions/memo'
    defs['memo'] = {'allOf': [{'$ref': '#/definitions/__memo'}]}
    validate_schema(schema)
