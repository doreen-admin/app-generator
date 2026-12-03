"""Every opt-in schema key the generator reads is declared in a schema the mandatory gate builds (Issue #1120).

An opt-in feature (`x-approval`, `x-splittable`, `x-state-machines`, ...) is only exercised by the
mandatory gate when a schema that a gate step builds declares it. Several features had no such
schema, so the gate passed while their generated code never compiled or ran.

What this test checks, mechanically:

* the keys: every quoted `x-...` string in the generator modules (`code_generator/*.py`);
* the gate-run schemas: the default `code_generator/json_schema.yaml` (built by `test:e2e:build`)
  plus every fixture directory that a fixture gate step of `.claude/commands/update-generator.md`
  names (read through `scripts/gate_plan.py`, `package.json` and the gate script). Steps the gate
  runs only on a condition (the path-triggered mobile suite, named specs) do not count. The fixture
  E2E gates do: they are path-triggered only locally, and CI runs each of them on every push that is
  not docs-only;
* a key is covered when it appears as a mapping key anywhere in one of those schemas.

A key with no coverage needs an entity in a gate-run fixture (preferably
`code_generator/tests/fixtures/security_matrix_e2e_gate/`), or an entry with a reason in
`code_generator/optin_feature_coverage_allowlist.yaml`. An allowlist entry for a key that is covered,
or that the generator no longer reads, fails as stale.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
GENERATOR_DIR = REPO_ROOT / 'code_generator'
DEFAULT_SCHEMA = GENERATOR_DIR / 'json_schema.yaml'
ALLOWLIST = GENERATOR_DIR / 'optin_feature_coverage_allowlist.yaml'
FIXTURES = 'code_generator/tests/fixtures'

KEY_RE = re.compile(r"""['"](x-[a-z][a-z0-9-]*)['"]""")
FIXTURE_REF_RE = re.compile(re.escape(FIXTURES) + r'/([A-Za-z0-9_]+)')
SCRIPT_REF_RE = re.compile(r'\bscripts/[A-Za-z0-9_./-]+\.(?:sh|py)\b')


def _load_gate_plan():
    spec = importlib.util.spec_from_file_location('gate_plan_for_coverage', REPO_ROOT / 'scripts' / 'gate_plan.py')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def generator_keys() -> set[str]:
    keys: set[str] = set()
    for path in sorted(GENERATOR_DIR.glob('*.py')):
        keys.update(KEY_RE.findall(path.read_text(encoding='utf-8')))
    return keys


def _fixture_dirs_of_script(script: Path) -> set[str]:
    """Fixture directories a gate script names outside its comments.

    Only the gate script itself: the helpers it calls are shared by several gates (and name other
    fixtures in their docstrings), so following them would credit a gate with schemas it never builds.
    """
    if not script.is_file():
        return set()
    code = '\n'.join(
        line for line in script.read_text(encoding='utf-8').splitlines()
        if not line.lstrip().startswith('#')
    )
    return set(FIXTURE_REF_RE.findall(code))


def gate_run_schemas() -> dict[str, list[Path]]:
    """Gate step command -> the schema files it builds."""
    gate_plan = _load_gate_plan()
    steps = gate_plan.gate_steps(REPO_ROOT, 'update-generator')
    npm_scripts = json.loads((REPO_ROOT / 'package.json').read_text(encoding='utf-8'))['scripts']
    result: dict[str, list[Path]] = {}
    for step in steps:
        if step.kind.conditional and step.kind.conditional != 'fixture-e2e':
            continue
        command = step.command
        if command == gate_plan.BUILD:
            result[command] = [DEFAULT_SCHEMA]
            continue
        if not (gate_plan.TSC_FIXTURE_RE.match(command) or gate_plan.E2E_FIXTURE_RE.match(command)):
            continue
        script_line = npm_scripts[command.removeprefix('npm run ')]
        dirs: set[str] = set()
        for ref in SCRIPT_REF_RE.findall(script_line):
            dirs |= _fixture_dirs_of_script(REPO_ROOT / ref)
        # The schema a gate builds is the fixture's json_schema.yaml; other YAML files there
        # (a security allowlist, for example) are not schemas.
        result[command] = sorted(
            path
            for d in dirs
            if (path := REPO_ROOT / FIXTURES / d / 'json_schema.yaml').is_file()
        )
    return result


def _mapping_keys(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                out.add(key)
            _mapping_keys(value, out)
    elif isinstance(node, list):
        for item in node:
            _mapping_keys(item, out)


def declared_keys(paths: list[Path]) -> set[str]:
    keys: set[str] = set()
    for path in paths:
        for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')):
            _mapping_keys(doc, keys)
    return keys


def load_allowlist() -> dict[str, str]:
    data = yaml.safe_load(ALLOWLIST.read_text(encoding='utf-8')) or {}
    entries = data.get('uncovered') or []
    result: dict[str, str] = {}
    for entry in entries:
        key, reason = entry.get('key'), (entry.get('reason') or '').strip()
        assert key and reason, f'{ALLOWLIST.name}: every entry needs a key and a reason: {entry!r}'
        assert key not in result, f'{ALLOWLIST.name}: {key} is listed twice'
        result[key] = reason
    return result


@pytest.fixture(scope='module')
def coverage():
    schemas = gate_run_schemas()
    covered = declared_keys(sorted({p for paths in schemas.values() for p in paths}))
    return schemas, covered, generator_keys(), load_allowlist()


def test_gate_run_schemas_are_found(coverage):
    """The discovery itself works: the default schema and the security fixture are both gate-run."""
    schemas, _, _, _ = coverage
    all_paths = {p for paths in schemas.values() for p in paths}
    assert DEFAULT_SCHEMA in all_paths
    assert REPO_ROOT / FIXTURES / 'security_matrix_e2e_gate' / 'json_schema.yaml' in all_paths
    empty = [command for command, paths in schemas.items() if not paths]
    assert not empty, f'fixture gate steps whose schema was not found from their script: {empty}'


def test_every_optin_key_is_declared_in_a_gate_run_schema(coverage):
    _, covered, keys, allowlist = coverage
    missing = sorted(keys - covered - set(allowlist))
    assert not missing, (
        'These schema keys are read by the generator but no schema the mandatory gate builds declares '
        'them, so their generated code never runs in the gate. Add an entity using each to a gate-run '
        'fixture (code_generator/tests/fixtures/security_matrix_e2e_gate/ is the default home), or add an '
        f'entry with a reason to {ALLOWLIST.relative_to(REPO_ROOT)}:\n  ' + '\n  '.join(missing)
    )


def test_allowlist_has_no_stale_entries(coverage):
    _, covered, keys, allowlist = coverage
    now_covered = sorted(k for k in allowlist if k in covered)
    not_read = sorted(k for k in allowlist if k not in keys)
    assert not now_covered, f'allowlisted keys now declared in a gate-run schema; remove them: {now_covered}'
    assert not not_read, f'allowlisted keys the generator no longer reads; remove them: {not_read}'
