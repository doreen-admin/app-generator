"""
Generated test helper: hand-written dependency values (helper_custom.ts).

helper.ts passes the values of every dependency row it creates, and the
`where` of every find-or-create lookup, through the entity's write-once
`helper_custom.ts` `dependencyValues(key, defaults)`. The runtime that checks
the result is `cypress/support/dependency-values.ts`.

It also calls the optional `afterDependencies(scope, rows, db)` with the rows it
made, so a consumer can add relations among them (Issue #1495); the runtime
re-reads the rows and refuses a changed foreign-key or system column
(test/cypress-support/dependency-values.test.ts).
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / 'code_generator'))

import generate  # noqa: E402
from generators_test import helper_context  # noqa: E402
from helpers.naming import to_camel_case, to_pascal_case  # noqa: E402
from manifest import ManifestRecorder  # noqa: E402
from test_x_exclusive_parents import PRISMA, _schema  # noqa: E402,F401
from test_x_exclusive_parents import models  # noqa: E402,F401

CONFIG = {
    'list': True, 'view': True, 'new': True, 'edit': True,
    'delete': True, 'api': False, 'test': True, 'fields': None,
}
TEMPLATES = REPO_ROOT / 'code_generator' / 'templates'


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True,
    )
    env.filters['pascal_case'] = to_pascal_case
    env.filters['camel_case'] = to_camel_case
    return env


def _helper(schema: dict, entity: str = 'placement') -> str:
    ctx = helper_context(entity, [], schema, entity, entity, CONFIG)
    return _env().get_template('test_helper.ts.jinja2').render(**ctx)


def _stub(parent: str = 'placement') -> str:
    return _env().get_template('helper_custom_stub.ts.jinja2').render(parent=parent)


# --- stub ------------------------------------------------------------------

def test_stub_has_no_auto_generated_marker():
    # The orphan sweep removes files that carry the marker.
    assert 'AUTO-GENERATED' not in _stub()


def test_stub_returns_defaults_and_imports_the_key_type_from_the_helper():
    stub = _stub()
    assert "import type { DependencyKey, DependencyRows } from './helper';" in stub
    assert 'export function dependencyValues(' in stub
    assert 'return defaults;' in stub


def test_stub_after_dependencies_does_nothing():
    stub = _stub()
    assert "import type { prisma } from '../db-helpers';" in stub
    body = stub[stub.index('export async function afterDependencies('):]
    assert "_scope: 'dependencies' | 'record'" in body
    assert '_rows: DependencyRows' in body
    assert '_db: typeof prisma' in body
    # no statement: the generated rows are used as they are
    assert 'await' not in body and 'return' not in body, body


def test_stub_names_the_consumer_location():
    assert 'prj/cypress/support/placement/helper_custom.ts' in _stub()


def test_stub_is_written_once_and_a_hand_edit_survives(tmp_path):
    saved = generate._manifest
    generate._manifest = ManifestRecorder()
    try:
        path = tmp_path / 'cypress' / 'support' / 'placement' / 'helper_custom.ts'
        generate._write_stub(path, _stub())
        assert path.read_text() == _stub()
        edited = _stub() + "\n// hand-written\n"
        path.write_text(edited)
        generate._write_stub(path, _stub())
        assert path.read_text() == edited
    finally:
        generate._manifest = saved


def test_stub_is_wired_into_generate_code_next_to_helper_ts():
    src = (REPO_ROOT / 'code_generator' / 'generate.py').read_text()
    assert re.search(r"_write_stub\(cypress_support / parent / 'helper_custom\.ts'", src)


# --- generated helper ------------------------------------------------------

def test_helper_imports_the_hook_and_the_runtime(models):
    text = _helper(_schema(models))
    assert "from '../dependency-values';" in text
    # A namespace import: a helper_custom.ts written before afterDependencies() existed has no such
    # export, and a named import of it would not compile.
    assert "import * as _helperCustom from './helper_custom';" in text
    assert '_helperCustom.dependencyValues' in text
    assert "Reflect.get(_helperCustom, 'afterDependencies')" in text


# --- afterDependencies() (Issue #1495) ---------------------------------------

def _function(text: str, name: str) -> str:
    body = text[text.index(f'export async function {name}('):]
    return body[:body.index('\n}\n') + 3]


def test_dependencies_end_with_the_after_dependencies_hook(models):
    text = _helper(_schema(models))
    deps_fn = _function(text, 'populatePlacementDependencies')
    m = re.search(r"const _rows = \{ (.+) \};\n  await _afterDeps\('dependencies', _rows\);\n  return _rows;", deps_fn)
    assert m, deps_fn
    assert 'alpha' in m.group(1) and 'beta' in m.group(1), m.group(1)


def test_helper_exports_the_row_names_and_maps_each_to_its_model(models):
    text = _helper(_schema(models))
    names = re.search(r'export type DependencyRowName = (.+);', text)
    assert names and "'alpha'" in names.group(1) and "'beta'" in names.group(1), text
    assert 'export type DependencyRows = Partial<Record<DependencyRowName, DependencyRow>>;' in text
    models_map = re.search(r'const _DEP_ROW_MODELS: Record<string, string> = (\{.*\});', text)
    assert models_map, text
    import json
    mapping = json.loads(models_map.group(1))
    assert mapping['alpha'] == 'alpha' and mapping['beta'] == 'beta', mapping
    # every mapped model has its column set, so the runtime knows the protected columns
    for model in set(mapping.values()):
        assert re.search(rf'\n  {model}: \{{ scalars:', text), model


def test_helper_without_dependencies_never_calls_the_hook(models):
    text = _helper(_schema(models), 'alpha')
    assert "_afterDeps('dependencies'" not in text
    assert "_afterDeps('record'" not in text
    assert 'export type DependencyRowName = never;' in text


def test_record_hook_runs_only_with_rows_made_for_the_record(models):
    """populate<Entity>Data calls the hook per record only when it makes rows for that record;
    the shared rows already went through it in populate<Entity>Dependencies()."""
    text = _helper(_schema(models))
    data_fn = _function(text, 'populatePlacementData')
    calls = re.findall(r"await _afterDeps\('record', \{ (.+) \}\);", data_fn)
    item_vars = re.findall(r'const (\w+)Item = await prisma\.(?!placement)\w+\.create', data_fn)
    if item_vars:
        assert calls, data_fn
        for var in item_vars:
            assert f'{var}: {var}Item' in calls[0], (calls, item_vars)
        assert data_fn.index("_afterDeps('record'") < data_fn.index('prisma.placement.create(')
    else:
        assert not calls, data_fn


def test_helper_exports_the_key_type_listing_every_dependency(models):
    text = _helper(_schema(models))
    m = re.search(r'export type DependencyKey = (.+);', text)
    assert m, text
    assert "'alpha.alpha'" in m.group(1) and "'beta.beta'" in m.group(1), m.group(1)


def test_every_dependency_create_goes_through_the_hook(models):
    text = _helper(_schema(models))
    deps_fn = text[text.index('export async function populatePlacementDependencies'):]
    deps_fn = deps_fn[:deps_fn.index('\nexport async function populatePlacementData')]
    for model in ('alpha', 'beta'):
        for m in re.finditer(rf'prisma\.{model}\.create\(\{{\s+data: (.*)', deps_fn):
            assert m.group(1).startswith('_dep('), m.group(0)


def test_per_row_dependency_create_uses_the_same_key(models):
    # placed_alpha is the required FK, so populatePlacementData creates it per row.
    text = _helper(_schema(models))
    keys = set(re.findall(r"_dep\('([^']+)'", text))
    assert 'alpha.placedAlpha' in keys or 'alpha.alpha' in keys, keys


def test_lookup_where_goes_through_the_hook(models):
    text = _helper(_schema(models))
    # every find-or-create lookup is wrapped, none is left as a bare where
    for m in re.finditer(r'findFirst\(\{\n\s+where: (.*)', text):
        assert m.group(1).startswith('_depWhere('), m.group(0)


def test_helper_carries_the_column_sets_for_validation(models):
    text = _helper(_schema(models))
    assert re.search(r'alpha: \{ scalars: \["name"\], protectedColumns: \[.*"id".*\] \}', text), text


def test_no_dependency_helper_exports_an_empty_key_type(models):
    text = _helper(_schema(models), 'alpha')
    assert 'export type DependencyKey = never;' in text


# --- runtime ---------------------------------------------------------------

NODE = shutil.which('node')

_DRIVER = r"""
const { dependencyData, dependencyLookup } = require(process.argv[2]);
const cols = { step: { scalars: ['name', 'step_type'], protectedColumns: ['id', 'creator_id', 'parent_id'] } };
const run = (fn, hook, d) => {
  try { return JSON.stringify(fn(hook, cols, 'step.step', 'step', d)); }
  catch (e) { return 'ERR:' + e.message; }
};
const d = { name: 'Test Step A', creator_id: 'u1', parent_id: 'p1' };
const out = {
  same: run(dependencyData, (k, x) => x, d),
  addPlain: run(dependencyData, (k, x) => ({ ...x, step_type: 'composite' }), d),
  changePlain: run(dependencyData, (k, x) => ({ ...x, name: 'X' }), d),
  unknown: run(dependencyData, (k, x) => ({ ...x, nope: 1 }), d),
  changeFk: run(dependencyData, (k, x) => ({ ...x, parent_id: 'p2' }), d),
  dropFk: run(dependencyData, (k, x) => ({ name: x.name, creator_id: x.creator_id }), d),
  addFk: run(dependencyData, (k, x) => ({ ...x, id: 'z' }), d),
  notObject: run(dependencyData, () => null, d),
  lookupAdds: run(dependencyLookup, (k, x) => ({ ...x, step_type: 'composite' }), { name: 'Test Step A' }),
  lookupUnknown: run(dependencyLookup, (k, x) => ({ ...x, nope: 1 }), { name: 'Test Step A' }),
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope='module')
def runtime_results(tmp_path_factory):
    if NODE is None:
        pytest.skip('node is not available')
    tsc = REPO_ROOT / 'node_modules' / '.bin' / 'tsc'
    if not tsc.exists():
        pytest.skip('typescript is not installed')
    out = tmp_path_factory.mktemp('depvals')
    subprocess.run(
        [str(tsc), '--outDir', str(out), '--module', 'commonjs', '--target', 'es2020',
         '--skipLibCheck', str(REPO_ROOT / 'cypress' / 'support' / 'dependency-values.ts')],
        check=True, capture_output=True,
    )
    driver = out / 'driver.js'
    driver.write_text(_DRIVER)
    res = subprocess.run(
        [NODE, str(driver), str(out / 'dependency-values.js')],
        check=True, capture_output=True, text=True,
    )
    import json
    return json.loads(res.stdout)


def test_runtime_passes_defaults_unchanged(runtime_results):
    assert not runtime_results['same'].startswith('ERR')


def test_runtime_allows_adding_and_changing_plain_columns(runtime_results):
    assert '"step_type":"composite"' in runtime_results['addPlain']
    assert '"name":"X"' in runtime_results['changePlain']


@pytest.mark.parametrize('case,needle', [
    ('unknown', 'returned "nope"'),
    ('changeFk', 'changed "parent_id"'),
    ('dropFk', 'dropped "parent_id"'),
    ('addFk', 'changed "id"'),
    ('notObject', 'must return an object'),
    ('lookupUnknown', 'returned "nope"'),
])
def test_runtime_fails_closed_naming_key_and_column(runtime_results, case, needle):
    msg = runtime_results[case]
    assert msg.startswith('ERR:'), msg
    assert needle in msg and 'step.step' in msg, msg


def test_runtime_lookup_receives_the_hook_value(runtime_results):
    assert '"step_type":"composite"' in runtime_results['lookupAdds']
