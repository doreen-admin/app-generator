"""Issue #1459: which labelField path a relation display column filters and
sorts by (build_context._relation_label_path), and the creator / updater audit
relations every list filters and sorts by (build_context._has_user_relation).

The paths are checked against hand-built Prisma models: every hop of a dotted
labelField must be a to-one relation and the last segment a String column.
"""
import warnings

import pytest

import build_context
from build_context import _has_user_relation, _relation_label_path
from schema_deriver import PrismaField, PrismaModel


def _col(name: str, prisma_type: str = 'String') -> PrismaField:
    return PrismaField(name=name, prisma_type=prisma_type, nullable=False, is_list=False)


def _rel(name: str, target: str, *, is_list: bool = False, nullable: bool = False) -> PrismaField:
    return PrismaField(name=name, prisma_type=target, nullable=nullable, is_list=is_list, is_relation_object=True)


def _model(name: str, *fields: PrismaField) -> PrismaModel:
    return PrismaModel(name=name, fields={f.name: f for f in fields})


MODELS = {
    'user': _model('user', _col('id'), _col('name')),
    'test_plan': _model('test_plan', _col('id'), _col('name'), _col('rank', 'Int'), _rel('cases', 'test_plan_case', is_list=True)),
    'test_case_version': _model('test_case_version', _col('id'), _col('title')),
    'test_plan_case': _model(
        'test_plan_case', _col('id'), _rel('test_plan', 'test_plan'),
        _rel('test_case_version', 'test_case_version', nullable=True),
    ),
    'progress_snapshot': _model('progress_snapshot', _col('id'), _rel('test_plan', 'test_plan')),
    'progress_run_status': _model(
        'progress_run_status', _col('id'),
        _rel('creator', 'user'), _rel('updater', 'user'),
    ),
    'no_audit': _model('no_audit', _col('id')),
}


@pytest.fixture(autouse=True)
def prisma_models():
    build_context.set_prisma_models(MODELS)
    yield
    build_context.set_prisma_models({})


def _path(target: str, label_field):
    return _relation_label_path('progress_run_status', 'x_id', target, label_field)


class TestRelationLabelPath:
    def test_single_column_label_is_returned_unchecked(self):
        assert _path('test_plan', 'name') == 'name'

    def test_composite_label_is_not_filterable(self):
        assert _path('test_plan', ['name', 'rank']) is None
        assert _path('test_plan', None) is None

    def test_two_hop_path(self):
        assert _path('progress_snapshot', 'test_plan.name') == 'test_plan.name'

    def test_three_hop_path_through_an_optional_relation(self):
        assert _path('test_plan_case', 'test_case_version.title') == 'test_case_version.title'
        assert (
            _relation_label_path('progress_run_status', 'test_case_run_id', 'test_plan_case', 'test_plan.name')
            == 'test_plan.name'
        )

    def test_unknown_segment_fails_with_its_name(self):
        with pytest.raises(ValueError, match=r"'progress_snapshot' has no field 'plan'"):
            _path('progress_snapshot', 'plan.name')
        with pytest.raises(ValueError, match=r"'test_plan' has no field 'title'"):
            _path('progress_snapshot', 'test_plan.title')

    def test_to_many_hop_fails(self):
        with pytest.raises(ValueError, match='to-many relation'):
            _path('test_plan', 'cases.id')

    def test_column_in_the_middle_fails(self):
        with pytest.raises(ValueError, match='is a column, not a relation'):
            _path('test_plan', 'name.x')

    def test_relation_as_last_segment_fails(self):
        with pytest.raises(ValueError, match='the last segment .* is a relation'):
            _path('progress_snapshot', 'test_plan.cases')

    def test_empty_segment_fails(self):
        with pytest.raises(ValueError, match='empty segment'):
            _path('progress_snapshot', 'test_plan..name')

    def test_non_string_label_column_is_not_filterable_with_a_warning(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            assert _path('progress_snapshot', 'test_plan.rank') is None
        assert any('not String' in str(w.message) for w in caught)

    def test_unregistered_target_model_is_unchecked(self):
        assert _path('ghost', 'a.b') == 'a.b'

    def test_without_registered_models_a_dotted_path_is_unchecked(self):
        build_context.set_prisma_models({})
        assert _path('progress_snapshot', 'anything.goes') == 'anything.goes'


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
