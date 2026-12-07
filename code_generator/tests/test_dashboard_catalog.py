"""
Tests for build_dashboard_catalog — catalog generation for dashboardable entities.
Covers existing kinds (fk, boolean, enum) and the new number/datetime kinds.
Also tests the dashboard_aggregate_route.ts.jinja2 template (Phase 5).
"""
import pytest
from pathlib import Path
from jinja2 import Environment, FileSystemLoader
from generators import build_dashboard_catalog

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = REPO_ROOT / 'code_generator' / 'templates'


def _schema(entities: dict) -> dict:
    """Wrap entity definitions into a minimal schema dict."""
    return {'definitions': entities}


def _entity(props: dict, dashboard: bool = True) -> dict:
    """Build a minimal entity definition."""
    return {
        'type': 'object',
        'x-display': {'dashboard': dashboard} if dashboard else {},
        'properties': {'id': {'type': 'string'}, **props},
    }


# ---------------------------------------------------------------------------
# Basic kind detection
# ---------------------------------------------------------------------------

def test_boolean_field_produces_boolean_kind():
    schema = _schema({
        '__task': _entity({'is_done': {'type': 'boolean'}}),
    })
    catalog = build_dashboard_catalog(schema)
    assert len(catalog) == 1
    field = catalog[0]['groupable_fields'][0]
    assert field['name'] == 'is_done'
    assert field['kind'] == 'boolean'


def test_integer_with_enum_produces_enum_kind():
    schema = _schema({
        '__task': _entity({'status': {'type': 'integer', 'enum': [0, 1, 2]}}),
    })
    catalog = build_dashboard_catalog(schema)
    field = catalog[0]['groupable_fields'][0]
    assert field['kind'] == 'enum'
    assert field['enum_values'] == ['0', '1', '2']


def test_enum_field_carries_the_namespace_of_its_translated_option_labels():
    native = {'type': 'string', 'enum': ['InProgress', 'Done'], '_prisma_native_enum_type': 'TaskStatus'}
    renamed = {'type': 'string', 'enum': ['A'], '_prisma_native_enum_type': 'Prio', 'x-enum-namespace': 'PrioLabels'}
    legacy = {'type': 'integer', 'enum': [0, 1], 'x-enum-namespace': 'Level'}
    bare = {'type': 'integer', 'enum': [0, 1]}
    schema = _schema({'__task': _entity({'status': native, 'prio': renamed, 'level': legacy, 'plain': bare})})
    fields = {f['name']: f for f in build_dashboard_catalog(schema)[0]['groupable_fields']}
    assert fields['status']['enum_namespace'] == 'TaskStatus'
    assert fields['prio']['enum_namespace'] == 'PrioLabels'
    assert fields['level']['enum_namespace'] == 'Level'
    assert fields['plain']['enum_namespace'] is None


def test_fk_field_produces_fk_kind():
    schema = _schema({
        'user': {'properties': {'name': {'type': 'string'}}},
        '__booking': _entity({
            'user_id': {
                'type': 'string',
                'x-relationship': {'type': 'many-to-one', 'target': 'user', 'labelField': 'name'},
            }
        }),
    })
    catalog = build_dashboard_catalog(schema)
    field = catalog[0]['groupable_fields'][0]
    assert field['kind'] == 'fk'
    assert field['fk_target'] == 'user'
    assert field['fk_label_parts'] == [{'path': 'name', 'kind': 'string'}]


# ---------------------------------------------------------------------------
# New kinds: number and datetime
# ---------------------------------------------------------------------------

def test_integer_without_enum_produces_number_kind():
    schema = _schema({
        '__product': _entity({'price': {'type': 'integer'}}),
    })
    catalog = build_dashboard_catalog(schema)
    assert len(catalog) == 1
    field = catalog[0]['groupable_fields'][0]
    assert field['name'] == 'price'
    assert field['kind'] == 'number'
    assert 'enum_values' not in field


def test_number_type_without_enum_produces_number_kind():
    schema = _schema({
        '__metric': _entity({'score': {'type': 'number'}}),
    })
    catalog = build_dashboard_catalog(schema)
    field = catalog[0]['groupable_fields'][0]
    assert field['kind'] == 'number'


def test_string_with_date_format_produces_datetime_kind():
    schema = _schema({
        '__leave_request': _entity({'start_date': {'type': 'string', 'format': 'date'}}),
    })
    catalog = build_dashboard_catalog(schema)
    field = catalog[0]['groupable_fields'][0]
    assert field['name'] == 'start_date'
    assert field['kind'] == 'datetime'
    assert field['datetime_format'] == 'date'


def test_string_with_datetime_format_produces_datetime_kind():
    schema = _schema({
        '__booking': _entity({'start_time': {'type': 'string', 'format': 'date-time'}}),
    })
    catalog = build_dashboard_catalog(schema)
    field = catalog[0]['groupable_fields'][0]
    assert field['kind'] == 'datetime'
    assert field['datetime_format'] == 'date-time'


def test_plain_string_field_excluded():
    """Plain strings without date format should not appear as groupable fields.
    The entity still appears in the catalog because audit FK fields (creator_id/updater_id)
    are always appended for every dashboardable entity.
    """
    schema = _schema({
        '__resource': _entity({'name': {'type': 'string'}}),
    })
    catalog = build_dashboard_catalog(schema)
    # Entity is present due to audit FK fields always being added.
    assert len(catalog) == 1
    field_names = [f['name'] for f in catalog[0]['groupable_fields']]
    assert 'name' not in field_names
    assert 'creator_id' in field_names
    assert 'updater_id' in field_names


# ---------------------------------------------------------------------------
# Exclusion rules
# ---------------------------------------------------------------------------

def test_entity_without_dashboard_flag_excluded():
    schema = _schema({
        '__hidden': _entity({'price': {'type': 'integer'}}, dashboard=False),
    })
    assert build_dashboard_catalog(schema) == []


def test_view_and_input_variants_excluded():
    """Only the raw ('__'-prefixed) entity is catalogued — the bare view
    (x-display lives on the raw entity, not the view) and any '_input'
    variant are excluded."""
    schema = _schema({
        'task': _entity({'is_done': {'type': 'boolean'}}),
        'task_input': _entity({'is_done': {'type': 'boolean'}}),
        '__task': _entity({'is_done': {'type': 'boolean'}}),
    })
    catalog = build_dashboard_catalog(schema)
    assert len(catalog) == 1
    assert catalog[0]['name'] == 'task'


def test_id_is_excluded_and_audit_fields_are_appended_once():
    """`id` is never groupable. created_at/updated_at are appended as date-time fields (so a chart
    can be bucketed by when records were created or last updated) and creator_id/updater_id as
    audit FK entries, each exactly once even if the schema also declares them as properties.
    """
    schema = _schema({
        '__task': _entity({
            'created_at': {'type': 'string', 'format': 'date-time'},
            'updated_at': {'type': 'string', 'format': 'date-time'},
            'creator_id': {'type': 'string'},
            'updater_id': {'type': 'string'},
            'is_done': {'type': 'boolean'},
        }),
    })
    catalog = build_dashboard_catalog(schema)
    fields = {f['name']: f for f in catalog[0]['groupable_fields']}
    names = [f['name'] for f in catalog[0]['groupable_fields']]
    assert 'id' not in names
    assert 'is_done' in names
    for audit in ('created_at', 'updated_at', 'creator_id', 'updater_id'):
        assert names.count(audit) == 1
    assert fields['created_at']['kind'] == 'datetime'
    assert fields['created_at']['datetime_format'] == 'date-time'
    assert fields['created_at']['label'] == 'Created At'
    assert fields['updated_at']['kind'] == 'datetime'
    assert fields['updated_at']['datetime_format'] == 'date-time'
    assert fields['creator_id']['kind'] == 'fk'
    assert fields['creator_id']['fk_target'] == 'user'


def test_every_dashboardable_entity_gets_the_audit_timestamps():
    """Even an entity with no other groupable field is catalogued, with created_at/updated_at."""
    schema = _schema({
        '__note': _entity({'body': {'type': 'string'}}),
        '__task': _entity({'is_done': {'type': 'boolean'}}),
    })
    catalog = build_dashboard_catalog(schema)
    assert {e['name'] for e in catalog} == {'note', 'task'}
    for entity in catalog:
        by_name = {f['name']: f for f in entity['groupable_fields']}
        assert by_name['created_at']['datetime_format'] == 'date-time'
        assert by_name['updated_at']['datetime_format'] == 'date-time'


def test_every_catalog_field_carries_a_label_and_a_kind_the_widget_editor_knows():
    """The widget editor lists a data source's fields by label and kind (components/dashboard/widget-rules.ts)."""
    schema = _schema({
        'user': {'properties': {'name': {'type': 'string'}}},
        '__task': _entity({
            'is_done': {'type': 'boolean'},
            'priority': {'type': 'integer', 'enum': [1, 2], 'x-enum-labels': ['Low', 'High']},
            'points': {'type': 'integer'},
            'due_on': {'type': 'string', 'format': 'date'},
            'owner_id': {'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': 'user', 'labelField': 'name'}},
        }),
    })
    fields = build_dashboard_catalog(schema)[0]['groupable_fields']
    assert fields
    for f in fields:
        assert f['label']
        assert f['kind'] in {'boolean', 'enum', 'fk', 'number', 'datetime'}


# ---------------------------------------------------------------------------
# Fixture schema integration — uses the actual json_schema.yaml
# ---------------------------------------------------------------------------

def test_sample_entities_number_and_datetime_kinds():
    """product.price → number kind; booking.start_time → datetime kind."""
    schema = _schema({
        '__product': _entity({'price': {'type': 'integer'}}),
        '__booking': _entity({
            'start_time': {'type': 'string', 'format': 'date-time'},
            'end_time': {'type': 'string', 'format': 'date-time'},
        }),
        '__leave_request': _entity({'start_date': {'type': 'string', 'format': 'date'}}),
    })

    catalog = build_dashboard_catalog(schema)
    by_name = {e['name']: e for e in catalog}

    # product.price should be number kind
    assert 'product' in by_name, 'product entity not in catalog'
    product_fields = {f['name']: f for f in by_name['product']['groupable_fields']}
    assert 'price' in product_fields
    assert product_fields['price']['kind'] == 'number'

    # booking.start_time should be datetime kind
    assert 'booking' in by_name, 'booking entity not in catalog'
    booking_fields = {f['name']: f for f in by_name['booking']['groupable_fields']}
    assert 'start_time' in booking_fields
    assert booking_fields['start_time']['kind'] == 'datetime'
    assert booking_fields['start_time']['datetime_format'] == 'date-time'

    # leave_request.start_date should be datetime kind
    assert 'leave_request' in by_name, 'leave_request entity not in catalog'
    lr_fields = {f['name']: f for f in by_name['leave_request']['groupable_fields']}
    assert 'start_date' in lr_fields
    assert lr_fields['start_date']['kind'] == 'datetime'
    assert lr_fields['start_date']['datetime_format'] == 'date'


# ---------------------------------------------------------------------------
# Phase 5: dashboard_aggregate_route.ts.jinja2 template
# ---------------------------------------------------------------------------

def _make_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    return env


def test_aggregate_route_template_renders():
    """Template renders without error with an empty context."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'aggregateForWidgetCore' in result


def test_aggregate_route_enforces_api_key_auth():
    """Route must authenticate via API key, not session."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'authenticate(request)' in result
    # Must NOT call getServerSession — the API-key path must be used.
    assert 'getServerSession' not in result


def test_aggregate_route_enforces_permission_check():
    """Route must call requireApiPermission to enforce entity-level authz."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'requireApiPermission' in result


def test_aggregate_route_validates_required_fields():
    """Route must validate entity_name and group_by_field presence."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'entity_name' in result
    assert 'group_by_field' in result
    assert '400' in result


def test_aggregate_route_returns_json():
    """Route must return NextResponse.json with the aggregate result."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'NextResponse.json' in result
    assert 'handleApiError' in result


# ---------------------------------------------------------------------------
# Phase 5 security: rejection tests — unknown field/bucket → 400
# ---------------------------------------------------------------------------

def test_aggregate_route_delegates_to_core():
    """Route must delegate to aggregateForWidgetCore, which validates fields."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    # aggregateForWidgetCore throws ApiError(400) for unknown field/bucket;
    # handleApiError converts it to a 400 JSON response.
    assert 'aggregateForWidgetCore' in result
    assert 'handleApiError' in result


def test_aggregate_route_no_raw_sql():
    """Route template must not contain any $queryRaw or Prisma.raw references."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert '$queryRaw' not in result
    assert '$executeRaw' not in result
    assert 'Prisma.raw' not in result
    assert '$queryRawUnsafe' not in result


def test_aggregate_route_handles_401_403():
    """Route must enforce auth before calling aggregateForWidgetCore."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    # authenticateApiKey raises ApiError(401) for missing/invalid key.
    # requireApiPermission raises ApiError(403) for insufficient permissions.
    assert 'authenticate(request)' in result
    assert 'requireApiPermission' in result


def test_aggregate_route_accepts_the_timezone_enum_literal_and_passes_it_through():
    env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)))
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'timezone?: string | null;' in result
    assert 'group_by_bucket, timezone, aggregate, value_field } = body;' in result
    assert 'resolveBucketGranularity(group_by_bucket),\n      timezone,' in result


# ---------------------------------------------------------------------------
# Row-level read scope (Issue #910)
# ---------------------------------------------------------------------------

def test_aggregate_route_passes_the_caller_to_the_core():
    """The core needs the acting user to apply permission and row-level scope."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'aggregateForWidgetCore(\n      actorId,\n      entity_name,' in result


def test_access_scope_template_renders_every_scope_fact():
    env = _make_env()
    result = env.get_template('dashboard_access_scope.ts.jinja2').render(scopes={
        'ticket': {
            'should_filter_by_org': True,
            'org_relationship_optional': False,
            'has_assignee_id': True,
            'is_self_only': False,
            'self_only_admin_bypass': False,
            'filter_values': {'status': [0, 1]},
        },
    })
    assert result.startswith('// AUTO-GENERATED')
    assert "'ticket': {" in result
    assert 'should_filter_by_org: true,' in result
    assert 'is_self_only: false,' in result
    assert 'filter_values: {"status": [0, 1]},' in result


def test_access_scope_template_renders_with_no_entities():
    env = _make_env()
    result = env.get_template('dashboard_access_scope.ts.jinja2').render(scopes={})
    assert 'DASHBOARD_ACCESS_SCOPES: Record<string, DashboardAccessScope> = {\n};' in result


def test_aggregate_route_takes_group_by_bucket_as_an_enum_string_literal():
    """Issue #912: the integer form is gone; the route validates through resolveBucketGranularity."""
    env = _make_env()
    result = env.get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'group_by_bucket?: string | null;' in result
    assert "import { resolveBucketGranularity } from '@/lib/dashboard/time-bucket';" in result
    assert 'BUCKET_LABELS' not in result
    assert 'resolveBucket(' not in result
    assert 'integer enum' not in result


def test_aggregate_route_returns_the_typed_problem_as_400():
    """A request the data source cannot answer is a 400 naming the setting, not a generic 500."""
    result = _make_env().get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'error instanceof WidgetProblemError' in result
    assert '{ error: error.message, code, setting, params }, { status: 400 }' in result


# --- Generated dashboard UI spec: widget row values ---------------------------------------------

def test_widget_test_values_are_none_for_an_empty_catalog():
    from generators_test import _dashboard_widget_catalog_values
    assert _dashboard_widget_catalog_values(_schema({'__plain': _entity({}, dashboard=False)})) is None


def test_widget_test_values_name_a_catalog_entity_and_fit_the_validation_rules():
    from generators_test import _apply_dashboard_widget_catalog_values, _dashboard_widget_catalog_values
    schema = _schema({'__order': _entity({'done': {'type': 'boolean'}})})
    values = _dashboard_widget_catalog_values(schema)
    assert values['entity_name'] == 'order'
    # created_at is a date-time field, so a time bucket and time zone are valid on the chosen group-by field.
    assert values['group_by_field'] == 'created_at' and values['bucket'] is True
    assert values['series_field'] and values['series_field'] != values['group_by_field']
    entry = {'create_obj': 'x', 'full_create_obj': 'x', 'native_enum_full_calls': []}
    _apply_dashboard_widget_catalog_values(entry, 'Widgets', schema)
    assert "entity_name: 'order'" in entry['create_obj']
    assert 'Test Entity Name' not in entry['full_create_obj']
    assert any("'stack_mode'" in c for c in entry['native_enum_full_calls'])
    assert any("'timezone'" in c for c in entry['native_enum_full_calls'])


# ---------------------------------------------------------------------------
# Issue #1450 / #1464: a dotted or list labelField reaches the catalog as its parts (one per path, with the kind of its
# column); the aggregate reads them with one nested select and composes the label (lib/dashboard/aggregate.test.ts).
# ---------------------------------------------------------------------------

def _fk(target: str) -> dict:
    return {'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': target}}


_LABEL_TARGETS = {
    'test_plan': {'properties': {'name': {'type': 'string'}}},
    'test_case_version': {'properties': {'title': {'type': 'string'}}},
    'test_plan_case': {'properties': {'test_case_version_id': _fk('test_case_version')}},
    'progress_snapshot': {'properties': {
        'test_plan_id': _fk('test_plan'),
        'captured_at': {'type': 'string', 'format': 'date-time'},
        'seq': {'type': 'integer'},
    }},
    'test_case_run': {'properties': {'test_plan_case_id': _fk('test_plan_case')}},
}


def _fk_labelled(target: str, label_field) -> dict:
    return {'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': target, 'labelField': label_field}}


def test_dotted_label_field_reaches_the_catalog_as_one_part():
    schema = _schema({
        **_LABEL_TARGETS,
        '__progress_entry': _entity({
            'progress_snapshot_id': _fk_labelled('progress_snapshot', 'test_plan.name'),
            'test_case_run_id': _fk_labelled('test_case_run', 'test_plan_case.test_case_version.title'),
        }),
    })
    fields = {f['name']: f for f in build_dashboard_catalog(schema)[0]['groupable_fields']}
    assert fields['progress_snapshot_id']['fk_label_parts'] == [{'path': 'test_plan.name', 'kind': 'string'}]
    assert fields['test_case_run_id']['fk_label_parts'] == [
        {'path': 'test_plan_case.test_case_version.title', 'kind': 'string'},
    ]


def test_list_label_field_reaches_the_catalog_as_its_parts_with_no_name_fallback():
    schema = _schema({
        **_LABEL_TARGETS,
        '__progress_entry': _entity({
            'progress_snapshot_id': _fk_labelled('progress_snapshot', ['test_plan.name', 'captured_at', 'seq']),
        }),
    })
    field = next(f for f in build_dashboard_catalog(schema)[0]['groupable_fields'] if f['kind'] == 'fk')
    assert field['fk_label_parts'] == [
        {'path': 'test_plan.name', 'kind': 'string'},
        {'path': 'captured_at', 'kind': 'date-time'},
        {'path': 'seq', 'kind': 'integer'},
    ]


def test_list_label_field_with_a_json_part_fails_generation():
    schema = _schema({
        'doc': {'properties': {'title': {'type': 'string'}, 'meta': {'type': 'object', '_prisma_json_type': True}}},
        '__entry': _entity({'doc_id': _fk_labelled('doc', ['title', 'meta'])}),
    })
    with pytest.raises(ValueError, match="labelField part 'meta' on target 'doc'"):
        build_dashboard_catalog(schema)


def test_catalog_template_renders_the_label_parts():
    schema = _schema({
        **_LABEL_TARGETS,
        '__progress_entry': _entity({
            'progress_snapshot_id': _fk_labelled('progress_snapshot', ['test_plan.name', 'captured_at']),
        }),
    })
    result = _make_env().get_template('dashboard_catalog.ts.jinja2').render(entities=build_dashboard_catalog(schema))
    assert "import type { LabelPart } from '@/lib/_label_parts';" in result
    assert ("kind: 'fk', fk_target: 'progress_snapshot', fk_label_parts: "
            '[{"kind": "string", "path": "test_plan.name"}, {"kind": "date-time", "path": "captured_at"}] },') in result
    assert "fk_label_parts: [{\"kind\": \"string\", \"path\": \"name\"}] }" in result
    assert 'fk_label_field' not in result


# ---------------------------------------------------------------------------
# Issue #907: what a widget may filter by is the entity list's own buildFilter input
# ---------------------------------------------------------------------------

def _list_ctx(**overrides) -> dict:
    """The sort_filter_* part of a build_context() result, for an entity like the list getters see it."""
    ctx = {
        'sort_filter_fields': ['title', 'status', 'points', 'amount', 'is_urgent', 'due_on', 'started_at',
                               'daily_time', 'project_id', 'approvable_id', 'id', 'created_at', 'updated_at',
                               'creator_id'],
        'sort_filter_field_kinds': {
            'title': 'string', 'status': 'enum', 'points': 'number', 'amount': 'decimal', 'is_urgent': 'boolean',
            'due_on': 'date', 'started_at': 'date', 'daily_time': 'date', 'project_id': 'string',
            'approvable_id': 'string', 'id': 'string', 'created_at': 'date', 'updated_at': 'date',
            'creator_id': 'string',
        },
        'sort_filter_relation_fields': [('project', [{'path': 'name', 'kind': 'string'}])],
        'sort_filter_enum_members': {'status': ['Open', 'Closed']},
        'sort_filter_decimal_scales': {'amount': 2},
        'sort_filter_panel_excluded': ['approvable_id'],
        'filtered_props': {
            'status': {'type': 'string', 'enum': ['Open', 'Closed'], '_prisma_native_enum_type': 'TicketStatus'},
            'due_on': {'type': 'string', 'format': 'date'},
            'started_at': {'type': 'string', 'format': 'date-time'},
            'daily_time': {'type': 'string', 'format': 'time'},
        },
        'parent_rels_raw': [
            {'prop_name': 'project_id', 'target': 'project', 'label_field': 'name'},
            {'prop_name': 'owner_id', 'target': 'user', 'label_field': 'email'},
            {'prop_name': 'snapshot_id', 'target': 'progress_snapshot', 'label_field': 'test_plan.name'},
            {'prop_name': 'site_id', 'target': 'site', 'label_field': ['name', 'code']},
        ],
        'selector_oto_rels': [],
    }
    ctx.update(overrides)
    return ctx


def test_filter_spec_carries_the_list_allow_list_kinds_enum_members_and_decimal_scales():
    from generators import dashboard_filter_spec
    spec = dashboard_filter_spec(_list_ctx())
    assert spec['allowed'] == _list_ctx()['sort_filter_fields']
    assert spec['kinds']['amount'] == 'decimal' and spec['kinds']['due_on'] == 'date'
    assert spec['enum_members'] == {'status': ['Open', 'Closed']}
    assert spec['decimal_scales'] == {'amount': 2}


def test_filter_spec_offers_the_list_panel_fields_plus_date_columns():
    from generators import dashboard_filter_spec
    fields = {f['key']: f for f in dashboard_filter_spec(_list_ctx())['fields']}
    assert fields['title'] == {'key': 'title', 'label': 'Title', 'kind': 'text'}
    assert fields['points']['kind'] == 'number' and fields['amount']['kind'] == 'decimal'
    assert fields['is_urgent']['kind'] == 'boolean'
    assert fields['status'] == {
        'key': 'status', 'label': 'Status', 'kind': 'enum', 'options': ['Open', 'Closed'], 'enum_namespace': 'TicketStatus',
    }
    # Dates (not offered by the list panel) get a day range; a time of day does not.
    assert fields['due_on']['date_format'] == 'date'
    assert fields['started_at']['date_format'] == 'date-time'
    assert fields['created_at']['date_format'] == 'date-time'
    assert 'daily_time' not in fields
    # Record ids, foreign keys and internal bridge FKs are not offered as panel fields.
    for key in ('id', 'creator_id', 'project_id', 'approvable_id'):
        assert key not in fields


def _str(path: str) -> list:
    return [{'path': path, 'kind': 'string'}]


def test_filter_spec_filters_every_reference_by_its_label():
    from generators import dashboard_filter_spec
    spec = dashboard_filter_spec(_list_ctx())
    # The list's relation display column, any other FK (a single-column, dotted (Issue #1459) or list (Issue #1464)
    # labelField), creator and updater; each as the list's own RELATION_FILTER_FIELDS entry.
    assert spec['relations'] == {
        'project': {'field': 'name'}, 'owner': {'field': 'email'}, 'snapshot': {'field': 'test_plan.name'},
        'site': {'parts': [{'path': 'name', 'kind': 'string'}, {'path': 'code', 'kind': 'string'}]},
        'creator': {'field': 'name'}, 'updater': {'field': 'name'},
    }
    relation_fields = [f for f in spec['fields'] if f.get('relation')]
    assert [f['key'] for f in relation_fields] == ['project', 'owner', 'snapshot', 'site', 'creator', 'updater']
    assert all(f['kind'] == 'text' for f in relation_fields)


def test_filter_spec_takes_build_contexts_checked_label_parts():
    """build_context's `relation_label_parts` (checked against schema.prisma) decides which FKs are filterable."""
    from generators import dashboard_filter_spec
    typed = [{'path': 'name', 'kind': 'string'}, {'path': 'opened_on', 'kind': 'date'}]
    spec = dashboard_filter_spec(_list_ctx(relation_label_parts={'project': _str('name'), 'site': typed}))
    assert spec['relations'] == {
        'project': {'field': 'name'}, 'site': {'parts': typed}, 'creator': {'field': 'name'}, 'updater': {'field': 'name'},
    }


def test_catalog_entry_carries_its_filter_spec_or_an_empty_one():
    from generators import dashboard_filter_spec
    schema = _schema({'__task': _entity({'done': {'type': 'boolean'}}), '__note': _entity({})})
    catalog = {e['name']: e for e in build_dashboard_catalog(schema, {'task': dashboard_filter_spec(_list_ctx())})}
    assert catalog['task']['filter']['relations']['project'] == {'field': 'name'}
    assert catalog['note']['filter'] == {
        'fields': [], 'allowed': [], 'kinds': {}, 'relations': {}, 'enum_members': {}, 'decimal_scales': {},
    }


def test_catalog_template_renders_the_filter_spec_as_typed_data():
    from generators import dashboard_filter_spec
    schema = _schema({'__task': _entity({'done': {'type': 'boolean'}})})
    entities = build_dashboard_catalog(schema, {'task': dashboard_filter_spec(_list_ctx())})
    result = _make_env().get_template('dashboard_catalog.ts.jinja2').render(entities=entities)
    assert "import type { DashboardFilterSpec } from './filter-conditions';" in result
    assert '  filter: DashboardFilterSpec;' in result
    # tojson sorts the keys.
    assert ('"relations": {"creator": {"field": "name"}, "owner": {"field": "email"}, "project": {"field": "name"}, '
            '"site": {"parts": [{"kind": "string", "path": "name"}, {"kind": "string", "path": "code"}]}, '
            '"snapshot": {"field": "test_plan.name"}, "updater": {"field": "name"}}') in result


def test_aggregate_route_takes_filter_conditions_and_refuses_the_former_fields():
    result = _make_env().get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'filter_conditions?: unknown;' in result
    assert 'if (body.filter !== undefined || body.conditions !== undefined) {' in result
    assert 'series_field,\n      filter_conditions,\n      resolveBucketGranularity(group_by_bucket),' in result
    assert 'AggregateFilter' not in result


# ---------------------------------------------------------------------------
# Issue #1473: what a widget with `aggregate: sum` may add up
# ---------------------------------------------------------------------------

def test_value_fields_are_the_integer_number_and_decimal_columns():
    schema = _schema({
        'project': {'properties': {'name': {'type': 'string'}}},
        '__order': _entity({
            'quantity': {'type': 'integer'},
            'score': {'type': 'number'},
            'amount': {'type': 'string', '_prisma_decimal_type': True, 'x-decimal-scale': 2},
            'tax': {'type': ['string', 'null'], '_prisma_decimal_type': True, 'x-decimal-scale': 2},
            # Not summable: an integer enum, text, a date, a boolean and a foreign key.
            'level': {'type': 'integer', 'enum': [0, 1]},
            'title': {'type': 'string'},
            'due_on': {'type': 'string', 'format': 'date'},
            'paid': {'type': 'boolean'},
            'project_id': {'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': 'project'}},
        }),
    })
    [entry] = build_dashboard_catalog(schema)
    assert entry['value_fields'] == [
        {'name': 'quantity', 'label': 'Quantity', 'kind': 'number'},
        {'name': 'score', 'label': 'Score', 'kind': 'number'},
        {'name': 'amount', 'label': 'Amount', 'kind': 'decimal'},
        {'name': 'tax', 'label': 'Tax', 'kind': 'decimal'},
    ]
    # A Decimal column is summable but still not a Group by field.
    assert 'amount' not in {f['name'] for f in entry['groupable_fields']}


def test_value_fields_are_empty_without_a_numeric_column():
    [entry] = build_dashboard_catalog(_schema({'__task': _entity({'title': {'type': 'string'}})}))
    assert entry['value_fields'] == []


def test_catalog_template_renders_the_value_fields():
    schema = _schema({'__order': _entity({
        'quantity': {'type': 'integer'},
        'amount': {'type': 'string', '_prisma_decimal_type': True, 'x-decimal-scale': 2},
    })})
    result = _make_env().get_template('dashboard_catalog.ts.jinja2').render(entities=build_dashboard_catalog(schema))
    assert "export type DashboardValueField = { name: string; label: string; kind: 'number' | 'decimal' };" in result
    assert "value_fields: DashboardValueField[];" in result
    assert "{ name: 'quantity', label: 'Quantity', kind: 'number' }," in result
    assert "{ name: 'amount', label: 'Amount', kind: 'decimal' }," in result


def test_aggregate_route_takes_the_aggregate_and_value_field():
    result = _make_env().get_template('dashboard_aggregate_route.ts.jinja2').render()
    assert 'aggregate?: string | null;' in result and 'value_field?: string | null;' in result
    assert '{ aggregate, value_field },' in result
