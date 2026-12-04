"""Issue #1459 / #1464: the label parts a relation display column filters and
sorts by (build_context._relation_label_parts), their RelationFilterMap entry
(relation_filter_ts), and the creator / updater audit relations every list
filters and sorts by (build_context._has_user_relation).

The paths are checked against hand-built Prisma models (every hop of a dotted
labelField must be a to-one relation, the last segment a column that is not
Json / Bytes) and take their kinds from a hand-built JSON schema.
"""
import warnings

import pytest

import build_context
from build_context import _has_user_relation, _relation_label_parts, relation_filter_entry, relation_filter_ts
from schema_deriver import PrismaField, PrismaModel


def _col(name: str, prisma_type: str = 'String') -> PrismaField:
    return PrismaField(name=name, prisma_type=prisma_type, nullable=False, is_list=False)


def _rel(name: str, target: str, *, is_list: bool = False, nullable: bool = False) -> PrismaField:
    return PrismaField(name=name, prisma_type=target, nullable=nullable, is_list=is_list, is_relation_object=True)


def _model(name: str, *fields: PrismaField) -> PrismaModel:
    return PrismaModel(name=name, fields={f.name: f for f in fields})


MODELS = {
    'user': _model('user', _col('id'), _col('name')),
    'test_plan': _model(
        'test_plan', _col('id'), _col('name'), _col('rank', 'Int'), _col('weight', 'Float'),
        _col('budget', 'Decimal'), _col('active', 'Boolean'), _col('state', 'PlanState'), _col('tier', 'Int'),
        _col('starts_on', 'DateTime'), _col('meta', 'Json'), _col('blob', 'Bytes'),
        _rel('cases', 'test_plan_case', is_list=True),
    ),
    'test_case_version': _model('test_case_version', _col('id'), _col('title')),
    'test_plan_case': _model(
        'test_plan_case', _col('id'), _rel('test_plan', 'test_plan'),
        _rel('test_case_version', 'test_case_version', nullable=True),
    ),
    'progress_snapshot': _model(
        'progress_snapshot', _col('id'), _rel('test_plan', 'test_plan'),
        _col('captured_at', 'DateTime'), _col('daily_at', 'DateTime'),
    ),
    'progress_run_status': _model(
        'progress_run_status', _col('id'),
        _rel('creator', 'user'), _rel('updater', 'user'),
    ),
    'no_audit': _model('no_audit', _col('id')),
}


def _fk(target: str) -> dict:
    return {'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': target}}


SCHEMA = {'definitions': {
    'user': {'properties': {'name': {'type': 'string'}}},
    'test_plan': {'properties': {
        'name': {'type': 'string'},
        'rank': {'type': 'integer'},
        'weight': {'type': 'number'},
        'budget': {'type': 'string', '_prisma_decimal_type': True},
        'active': {'type': 'boolean'},
        'state': {'type': 'string', 'enum': ['draft', 'live'], '_prisma_native_enum_type': 'PlanState'},
        'tier': {'type': 'integer', 'enum': ['free', 'pro']},
        'starts_on': {'type': ['string', 'null'], 'format': 'date'},
        'meta': {'type': 'object', '_prisma_json_type': True},
        'blob': {'type': 'string', 'format': 'binary'},
        'virtual_label': {'type': 'string'},
    }},
    'test_case_version': {'properties': {'title': {'type': 'string'}}},
    'test_plan_case': {'properties': {
        'test_plan_id': _fk('test_plan'),
        'test_case_version_id': _fk('test_case_version'),
    }},
    'progress_snapshot': {'properties': {
        'test_plan_id': _fk('test_plan'),
        'captured_at': {'type': 'string', 'format': 'date-time'},
        'daily_at': {'type': 'string', 'format': 'time'},
    }},
}}


@pytest.fixture(autouse=True)
def prisma_models():
    build_context.set_prisma_models(MODELS)
    yield
    build_context.set_prisma_models({})


def _parts(target: str, label_field):
    return _relation_label_parts('progress_run_status', 'x_id', target, label_field, SCHEMA)


def _paths(target: str, label_field):
    parts = _parts(target, label_field)
    return None if parts is None else [p['path'] for p in parts]


class TestRelationLabelParts:
    def test_single_column_label(self):
        assert _parts('test_plan', 'name') == [{'path': 'name', 'kind': 'string'}]

    def test_missing_label_field_means_name(self):
        assert _paths('test_plan', None) == ['name']
        assert _paths('test_plan', []) == ['name']

    def test_list_label_keeps_the_order_and_the_kinds(self):
        assert _parts('progress_snapshot', ['test_plan.name', 'captured_at', 'daily_at']) == [
            {'path': 'test_plan.name', 'kind': 'string'},
            {'path': 'captured_at', 'kind': 'date-time'},
            {'path': 'daily_at', 'kind': 'time'},
        ]

    def test_every_supported_kind(self):
        parts = {p['path']: p for p in _parts(
            'test_plan', ['rank', 'weight', 'budget', 'active', 'state', 'tier', 'starts_on'],
        )}
        assert parts['rank'] == {'path': 'rank', 'kind': 'integer'}
        assert parts['weight'] == {'path': 'weight', 'kind': 'number'}
        assert parts['budget'] == {'path': 'budget', 'kind': 'decimal'}
        assert parts['active'] == {'path': 'active', 'kind': 'boolean'}
        assert parts['state'] == {'path': 'state', 'kind': 'enum', 'members': ['draft', 'live']}
        assert parts['tier'] == {'path': 'tier', 'kind': 'integer', 'labels': ['free', 'pro']}
        assert parts['starts_on'] == {'path': 'starts_on', 'kind': 'date'}

    def test_two_hop_path(self):
        assert _paths('progress_snapshot', 'test_plan.name') == ['test_plan.name']

    def test_three_hop_path_through_an_optional_relation(self):
        assert _paths('test_plan_case', 'test_case_version.title') == ['test_case_version.title']

    def test_non_string_dotted_label_column_is_filterable(self):
        # Before Issue #1464 a non-String label column made the relation unfilterable.
        assert _parts('progress_snapshot', 'test_plan.rank') == [{'path': 'test_plan.rank', 'kind': 'integer'}]

    def test_unknown_segment_fails_with_its_name(self):
        with pytest.raises(ValueError, match=r"'progress_snapshot' has no field 'plan'"):
            _parts('progress_snapshot', 'plan.name')
        with pytest.raises(ValueError, match=r"'test_plan' has no field 'title'"):
            _parts('progress_snapshot', 'test_plan.title')

    def test_unknown_segment_in_a_list_fails(self):
        with pytest.raises(ValueError, match=r"'test_plan' has no field 'title'"):
            _parts('progress_snapshot', ['captured_at', 'test_plan.title'])

    def test_to_many_hop_fails(self):
        with pytest.raises(ValueError, match='to-many relation'):
            _parts('test_plan', 'cases.id')

    def test_column_in_the_middle_fails(self):
        with pytest.raises(ValueError, match='is a column, not a relation'):
            _parts('test_plan', 'name.x')

    def test_relation_as_last_segment_fails(self):
        with pytest.raises(ValueError, match='the last segment .* is a relation'):
            _parts('progress_snapshot', 'test_plan.cases')

    def test_empty_segment_fails(self):
        with pytest.raises(ValueError, match='empty segment'):
            _parts('progress_snapshot', 'test_plan..name')

    def test_json_and_bytes_parts_fail(self):
        with pytest.raises(ValueError, match='is Json'):
            _parts('test_plan', ['name', 'meta'])
        with pytest.raises(ValueError, match='is Bytes'):
            _parts('progress_snapshot', 'test_plan.blob')

    def test_json_part_fails_without_a_prisma_model(self):
        build_context.set_prisma_models({})
        with pytest.raises(ValueError, match='JSON|object'):
            _parts('test_plan', 'meta')

    def test_virtual_label_column_is_not_filterable_with_a_warning(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            assert _parts('test_plan', 'virtual_label') is None
        assert any('not a column of the Prisma model' in str(w.message) for w in caught)

    def test_path_the_json_schema_cannot_resolve_is_not_filterable_with_a_warning(self):
        build_context.set_prisma_models({})
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            assert _parts('test_plan', 'nonexistent') is None
        assert any('not filterable or sortable' in str(w.message) for w in caught)

    def test_without_registered_models_the_paths_are_unchecked_but_typed(self):
        build_context.set_prisma_models({})
        assert _parts('progress_snapshot', 'test_plan.rank') == [{'path': 'test_plan.rank', 'kind': 'integer'}]


class TestRelationFilterEntry:
    def test_one_text_column_keeps_the_field_entry(self):
        parts = [{'path': 'test_plan.name', 'kind': 'string'}]
        assert relation_filter_entry(parts) == {'field': 'test_plan.name'}
        assert relation_filter_ts(parts) == "{ field: 'test_plan.name' }"

    def test_any_other_label_is_a_parts_entry(self):
        parts = [{'path': 'name', 'kind': 'string'}, {'path': 'captured_at', 'kind': 'date-time'}]
        assert relation_filter_entry(parts) == {'parts': parts}
        assert relation_filter_ts(parts) == (
            '{ parts: [{"path": "name", "kind": "string"}, {"path": "captured_at", "kind": "date-time"}] }'
        )
        assert relation_filter_entry([{'path': 'rank', 'kind': 'integer'}]) == {
            'parts': [{'path': 'rank', 'kind': 'integer'}],
        }


class TestHasUserRelation:
    def test_model_with_creator_and_updater(self):
        assert _has_user_relation('progress_run_status', 'creator')
        assert _has_user_relation('progress_run_status', 'updater')

    def test_model_without_audit_relations(self):
        assert not _has_user_relation('no_audit', 'creator')
        assert not _has_user_relation('unknown_model', 'creator')

    def test_a_scalar_named_creator_does_not_count(self):
        build_context.set_prisma_models({**MODELS, 'odd': _model('odd', _col('creator'))})
        assert not _has_user_relation('odd', 'creator')

    def test_without_registered_models(self):
        build_context.set_prisma_models({})
        assert not _has_user_relation('progress_run_status', 'creator')
