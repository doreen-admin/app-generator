"""
Earlier x-bridge forms are refused with a message naming the current one
(Issue #1453, schema-yaml-configuration.md §7.6).

  - the array form (`[{role, target, via, kind}]`), a field annotation that
    build_context.py's canonicalize_bridges() used to turn into a
    one-to-one_bridge x-relationship: write that x-relationship on the field;
  - the object form with `child` / `parentCardinality` and parent entries
    `{role, target, labelField}`, which drove a parent picker on the child's
    own screens: an x-bridge child has no screens now, so `parents` lists
    entity names only.

Run:
    cd code_generator && python -m pytest tests/test_bridge_migration.py -v
"""
import pytest

from tests.test_bridge_validation import _schema
from validate import SchemaValidationError, validate_schema


def _errors(schema: dict) -> str:
    with pytest.raises(SchemaValidationError) as exc:
        validate_schema(schema)
    return str(exc.value)


def test_array_form_is_refused():
    schema = _schema()
    schema['definitions']['memo']['x-bridge'] = [
        {'role': 'thread', 'target': 'commentable', 'via': 'memoable_id', 'kind': 'one_to_one_bridge'},
    ]
    assert "x-bridge must be a mapping" in _errors(schema)


def test_child_and_parent_cardinality_keys_are_refused():
    schema = _schema()
    schema['definitions']['memo']['x-bridge'].update({'child': 'memo', 'parentCardinality': 'exactlyOne'})
    message = _errors(schema)
    assert "x-bridge keys ['child', 'parentCardinality'] are no longer used" in message
    assert "{name: <bridge>, parents: [<entity>, ...]}" in message


def test_role_target_label_field_parent_entries_are_refused():
    schema = _schema()
    schema['definitions']['memo']['x-bridge']['parents'] = [
        {'role': 'work_hub', 'target': 'work', 'labelField': 'name'},
    ]
    assert "The role/target/labelField form is no longer used" in _errors(schema)
