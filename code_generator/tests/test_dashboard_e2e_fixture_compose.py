"""
The dashboard-e2e-gate fixture (code_generator/tests/fixtures/dashboard_e2e_gate/) is merged into a disposable
copy of the app by scripts/compose_child_datagrid_e2e_fixture.py. These tests check, without docker or a browser,
that the merge works, never edits the repository's own files, and yields a schema whose dashboard catalog and
filter spec are what the gate's specs read (Issues #907 and #1450).
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = REPO_ROOT / 'code_generator' / 'tests' / 'fixtures' / 'dashboard_e2e_gate'
COMPOSE = REPO_ROOT / 'scripts' / 'compose_child_datagrid_e2e_fixture.py'
ENTITIES = ('dg_project', 'dg_milestone', 'dg_release', 'dg_ticket')


@pytest.fixture()
def app_copy(tmp_path):
    (tmp_path / 'code_generator').mkdir()
    (tmp_path / 'prisma').mkdir()
    shutil.copy(REPO_ROOT / 'code_generator' / 'json_schema.yaml', tmp_path / 'code_generator')
    shutil.copy(REPO_ROOT / 'code_generator' / 'json_schema_internal.yaml', tmp_path / 'code_generator')
    shutil.copy(REPO_ROOT / 'prisma' / 'schema.prisma', tmp_path / 'prisma')
    return tmp_path


def _compose(app_dir: Path):
    return subprocess.run([sys.executable, str(COMPOSE), str(FIXTURE_DIR), str(app_dir)],
                          capture_output=True, text=True)


def _derived_schema(app_dir: Path) -> dict:
    generated = app_dir / 'code_generator' / '.generated'
    generated.mkdir()
    schema_out = generated / 'json_schema.yaml'
    derive = subprocess.run(
        [sys.executable, str(REPO_ROOT / 'code_generator' / 'build_user_schema.py'),
         str(app_dir / 'code_generator' / 'json_schema.yaml'),
         str(app_dir / 'prisma' / 'schema.prisma'), '--out', str(schema_out)],
        capture_output=True, text=True, cwd=app_dir,
        env={'PYTHONPATH': str(REPO_ROOT / 'code_generator'), 'PATH': '/usr/bin:/bin'},
    )
    assert derive.returncode == 0, derive.stderr[-2000:]
    import yaml
    return yaml.safe_load(schema_out.read_text())


def test_compose_adds_the_fixture_entities_and_models(app_copy):
    result = _compose(app_copy)
    assert result.returncode == 0, result.stderr
    schema = (app_copy / 'code_generator' / 'json_schema.yaml').read_text()
    prisma = (app_copy / 'prisma' / 'schema.prisma').read_text()
    for entity in ENTITIES:
        assert f'\n  {entity}:\n' in schema
        assert f'model {entity} {{' in prisma
    assert 'created_dg_tickets dg_ticket[] @relation("DgTicketCreator")' in prisma


def test_compose_leaves_the_repositorys_own_files_alone(app_copy):
    before = {p: p.read_bytes() for p in (REPO_ROOT / 'code_generator' / 'json_schema.yaml',
                                          REPO_ROOT / 'prisma' / 'schema.prisma')}
    assert _compose(app_copy).returncode == 0
    assert all(p.read_bytes() == data for p, data in before.items())
    assert 'dg_ticket' not in before[REPO_ROOT / 'prisma' / 'schema.prisma'].decode()


def test_composed_schema_gives_the_catalog_and_filter_spec_the_specs_read(app_copy):
    assert _compose(app_copy).returncode == 0
    schema = _derived_schema(app_copy)
    sys.path.insert(0, str(REPO_ROOT / 'code_generator'))
    from build_context import build_context, set_prisma_models
    from generate_types import extract_entities
    from generators import build_dashboard_catalog, dashboard_filter_spec
    from schema_deriver import parse_prisma_schema
    from validate import validate_schema

    validate_schema(schema)
    entity = next(e for e in extract_entities(schema) if e['model'] == 'dg_ticket')
    # As generate.py does: without the parsed schema.prisma, build_context() narrows nothing, and a column the
    # fixture forgot to index (Issue #901) would pass here and fail only in the browser gate.
    set_prisma_models(parse_prisma_schema(app_copy / 'prisma' / 'schema.prisma'))
    try:
        ctx = build_context(entity, schema)
        spec = dashboard_filter_spec(ctx)
    finally:
        set_prisma_models({})
    catalog = build_dashboard_catalog(schema, {'dg_ticket': spec})
    assert [e['name'] for e in catalog] == ['dg_ticket']
    fields = {f['name']: f for f in catalog[0]['groupable_fields']}
    # Issue #1450: the dotted labelField reaches the catalog as one part.
    assert fields['milestone_id']['fk_label_parts'] == [{'path': 'project.name', 'kind': 'string'}]
    # Issue #1464: a list labelField reaches it as its parts, a text and a date-time part (no 'name' fallback).
    assert fields['release_id']['fk_label_parts'] == [
        {'path': 'name', 'kind': 'string'}, {'path': 'shipped_at', 'kind': 'date-time'},
    ]
    # Issue #907: every kind the specs filter by.
    kinds = {f['key']: f['kind'] for f in spec['fields']}
    assert kinds == {**kinds, 'title': 'text', 'status': 'enum', 'points': 'number', 'amount': 'decimal',
                     'is_urgent': 'boolean', 'due_on': 'date', 'project': 'text'}
    assert spec['relations']['project'] == {'field': 'name'}
    # Issue #1459: a labelField through a relation is filterable by label (as in the list), and so are
    # creator / updater.
    assert spec['relations']['milestone'] == {'field': 'project.name'}
    assert spec['relations']['creator'] == {'field': 'name'} and spec['relations']['updater'] == {'field': 'name'}
    # Issue #1464: a list labelField too, by its parts.
    release_parts = [{'path': 'name', 'kind': 'string'}, {'path': 'shipped_at', 'kind': 'date-time'}]
    assert spec['relations']['release'] == {'parts': release_parts}
    # The list (RELATION_FILTER_FIELDS / the panel): the table's relation columns, then creator / updater.
    name = [{'path': 'name', 'kind': 'string'}]
    assert ctx['sort_filter_relation_fields'] == [
        ('project', name), ('milestone', [{'path': 'project.name', 'kind': 'string'}]), ('release', release_parts),
        ('creator', name), ('updater', name),
    ]
    assert "'milestone': { field: 'project.name' }" in ctx['relation_filter_fields_quoted']
    assert ("'release': { parts: [{\"path\": \"name\", \"kind\": \"string\"}, "
            "{\"path\": \"shipped_at\", \"kind\": \"date-time\"}] }") in ctx['relation_filter_fields_quoted']
    assert spec['enum_members']['status'] == ['open', 'closed', 'blocked']
    assert spec['decimal_scales'] == {'amount': 2}
