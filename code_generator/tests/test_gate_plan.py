"""scripts/gate_plan.py: the completion-gate ledger and re-verification plan (Issue #1451).

See docs/knowledge/gate-reverification.md. The real command files are checked for a parseable step list
and Run order; the planning rules run against a throwaway git repository with a copy of them.
"""
import importlib.util
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / 'scripts' / 'gate_plan.py'
HOOKS = REPO_ROOT / '.claude' / 'hooks' / 'project_hooks.py'


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gp = _load(SCRIPT, 'gate_plan_under_test')


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                           *args], capture_output=True, text=True, check=True).stdout


# --------------------------------------------------------------------------- the real command files

@pytest.mark.parametrize('task_type', gp.TASK_TYPES)
def test_every_gate_step_is_known_and_in_the_run_order_once(task_type):
    steps = gp.gate_steps(REPO_ROOT, task_type)  # raises on an unknown command or a bad Run order
    assert steps, task_type
    ids = [s.id for s in steps]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize('task_type', gp.TASK_TYPES)
def test_run_order_keeps_lint_first_and_the_build_before_its_users(task_type):
    steps = gp.gate_steps(REPO_ROOT, task_type)
    phases = [s.phase for s in steps]
    assert phases == sorted(phases), 'steps are listed phase by phase'
    commands = [s.command for s in steps]
    if gp.LINT in commands:
        # Lint must see a tree generate-code has not touched (lint-gate-must-match-ci-precondition.md).
        assert commands[0] == gp.LINT
    if gp.BUILD in commands:
        build_at = commands.index(gp.BUILD)
        for index, step in enumerate(steps):
            if step.kind.needs_build:
                assert index > build_at, f'{task_type} step {step.id} runs before the build it needs'


def test_update_generator_runs_cheap_checks_first():
    steps = gp.gate_steps(REPO_ROOT, 'update-generator')
    phase0 = {s.command for s in steps if s.phase == 0}
    assert {'bash scripts/semgrep_scan.sh', 'npm run check:handwritten-routes', 'npm run test:vitest',
            'pip-audit -r requirements.txt'} <= phase0
    heavy = {s.command for s in steps if s.phase == 2}
    assert 'npm run test:e2e:cy:ui' in heavy and 'npm run test:child-datagrid-e2e-gate' in heavy


def test_every_package_gate_script_has_a_kind():
    scripts = json.loads((REPO_ROOT / 'package.json').read_text())['scripts']
    for name in scripts:
        if name.endswith('-gate'):
            gp.kind_of(f'npm run {name}')


@pytest.mark.parametrize('path,layer', [
    ('code_generator/templates/service.ts.jinja2', gp.G),
    ('prisma/schema.prisma', gp.G),
    ('scripts/seed-baseline.ts', gp.G),
    ('package.json', gp.G),
    ('something/new.ts', gp.G),
    ('lib/authz.ts', gp.C),
    ('prisma/sql/api_key_multi_migration.sql', gp.C),
    ('.claude/commands/update-code.md', gp.C),
    ('docs/consumer-commands/update-code.md', gp.C),
    ('cypress/support/settings-save-helpers.ts', gp.S),
    ('cypress.config.ts', gp.S),
    ('cypress/e2e/api/api_key_scope.cy.ts', gp.T),
    ('docs/knowledge/api-key-scope.md', gp.D),
    ('README_ja.md', gp.D),
    ('code_generator/tests/test_gate_plan.py', gp.F),
    ('code_generator/tests/fixtures/dashboard_e2e_gate/schema_additions.prisma', gp.F),
])
def test_layers(path, layer):
    assert gp.layer_of(path) == layer


# --------------------------------------------------------------------------- planning in a scratch repository

PACKAGE = {'scripts': {
    'test:e2e:cy:api': 'node scripts/run-e2e.js x \'cypress run --spec \\"cypress/e2e/api/**\\"\'',
    'test:e2e:cy:ui': 'node scripts/run-e2e.js x \'cypress run --spec \\"cypress/e2e/*.cy.ts,cypress/e2e/auth/**\\"\'',
}}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / 'repo'
    (root / '.claude' / 'commands').mkdir(parents=True)
    for task_type in gp.TASK_TYPES:
        shutil.copy(REPO_ROOT / '.claude' / 'commands' / f'{task_type}.md', root / '.claude' / 'commands')
    (root / 'package.json').write_text(json.dumps(PACKAGE))
    for rel in ('lib/a.ts', 'code_generator/gen.py', 'cypress/support/h.ts', 'cypress/e2e/api/a.cy.ts',
                'cypress/e2e/b.cy.ts', 'docs/knowledge/x.md'):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text('1\n')
    (root / '.gitignore').write_text('/.generated-manifest.json\n/gen-out/\n')
    _git(root, 'init', '-q')
    _git(root, 'add', '.')
    _git(root, 'commit', '-q', '-m', 'init')
    return root


def actions(root: Path, task_type: str, **kw) -> dict[str, str]:
    return {e['command'] if not e['specs'] else gp.command_for(e): e['action']
            for e in gp.plan(root, task_type, check_paths=False, **kw)}


def pass_all(root: Path, task_type: str, specs=None):
    for entry in gp.plan(root, task_type, specs, check_paths=False):
        if entry['action'] != 'n/a':
            gp.record_pass(root, entry['key'], gp.work_tree_id(root))


def test_tree_id_ignores_ignored_files_and_leaves_the_index_alone(repo):
    before = gp.work_tree_id(repo)
    (repo / 'gen-out').mkdir()
    (repo / 'gen-out' / 'x.ts').write_text('generated')
    assert gp.work_tree_id(repo) == before
    (repo / 'new.ts').write_text('untracked')
    assert gp.work_tree_id(repo) != before
    assert _git(repo, 'status', '--porcelain') == '?? new.ts\n'


def test_nothing_recorded_means_every_step_runs(repo):
    acts = actions(repo, 'update-code')
    assert acts['npm run lint'] == 'run'
    assert acts['npm run test:e2e:cy:spec -- <spec> [<spec> ...]'] == 'n/a'


def test_same_tree_carries_everything(repo):
    pass_all(repo, 'update-generator')
    acts = actions(repo, 'update-generator')
    assert set(acts.values()) <= {'carry', 'n/a'}


def test_hand_written_code_change_reruns_the_update_code_gate_only(repo):
    pass_all(repo, 'update-generator')
    (repo / 'lib' / 'a.ts').write_text('2\n')
    (repo / '.generated-manifest.json').write_text('{}')
    acts = actions(repo, 'update-generator')
    for command in ('npm run lint', 'npm run test:pytest', 'npm run test:vitest', 'npm run test:e2e:build',
                    'npm run check:generated', 'npm run check:security-matrix', 'npm run check:handwritten-routes',
                    'bash scripts/semgrep_scan.sh', 'npm run test:e2e:cy:api'):
        assert acts[command] == 'run', command
    for command in ('npm run test:e2e:cy:ui', 'npm run test:child-datagrid-e2e-gate', 'npm run test:mention-gate',
                    'pip-audit -r requirements.txt', 'npm run test:e2e:mobile:pw'):
        assert acts[command] == 'carry', command


def test_generator_change_reruns_everything(repo):
    pass_all(repo, 'update-generator')
    (repo / 'code_generator' / 'gen.py').write_text('2\n')
    assert set(actions(repo, 'update-generator').values()) <= {'run', 'n/a'}


def test_unknown_path_reruns_everything(repo):
    pass_all(repo, 'update-generator')
    (repo / 'brand-new-dir').mkdir()
    (repo / 'brand-new-dir' / 'f.txt').write_text('x')
    assert set(actions(repo, 'update-generator').values()) <= {'run', 'n/a'}


def test_cypress_support_change_reruns_every_cypress_run_but_not_vitest(repo):
    pass_all(repo, 'update-generator')
    (repo / 'cypress' / 'support' / 'h.ts').write_text('2\n')
    (repo / '.generated-manifest.json').write_text('{}')
    acts = actions(repo, 'update-generator')
    for command in ('npm run test:e2e:cy:api', 'npm run test:e2e:cy:ui', 'npm run test:leak-canary-gate',
                    'npm run lint', 'bash scripts/semgrep_scan.sh', 'npm run test:pytest'):
        assert acts[command] == 'run', command
    for command in ('npm run test:vitest', 'npm run test:mention-gate', 'npm run check:handwritten-routes'):
        assert acts[command] == 'carry', command


def test_a_changed_spec_reruns_only_that_spec_of_its_suite(repo):
    pass_all(repo, 'update-generator')
    (repo / 'cypress' / 'e2e' / 'api' / 'a.cy.ts').write_text('2\n')
    (repo / '.generated-manifest.json').write_text('{}')
    acts = actions(repo, 'update-generator')
    assert acts['npm run test:e2e:cy:spec -- cypress/e2e/api/a.cy.ts'] == 'specs'
    assert acts['npm run test:e2e:cy:ui'] == 'carry'
    assert acts['npm run test:child-datagrid-e2e-gate'] == 'carry'
    assert acts['npm run test:vitest'] == 'carry'


def test_docs_change_reruns_only_what_reads_docs(repo):
    pass_all(repo, 'update-generator')
    (repo / 'docs' / 'knowledge' / 'x.md').write_text('2\n')
    acts = actions(repo, 'update-generator')
    assert {c for c, a in acts.items() if a == 'run'} == {'npm run test:pytest', 'npm run check:readme-sync'}


def test_lint_rerun_forces_the_build_its_cleanup_removes(repo):
    pass_all(repo, 'update-code')
    (repo / 'cypress' / 'e2e' / 'api' / 'a.cy.ts').write_text('2\n')
    acts = actions(repo, 'update-code')
    assert acts['npm run lint'] == 'run'
    assert acts['npm run test:e2e:build'] == 'run'


def test_pass_records_are_shared_between_task_types(repo):
    pass_all(repo, 'update-generator')
    (repo / 'lib' / 'a.ts').write_text('2\n')
    pass_all(repo, 'update-code')
    # The update-code passes count for update-generator; Semgrep reads hand-written code but is not in update-code.
    acts = actions(repo, 'update-generator')
    assert {c for c, a in acts.items() if a == 'run'} == {'bash scripts/semgrep_scan.sh'}


def test_cumulative_diff_keeps_an_earlier_generator_change(repo):
    pass_all(repo, 'update-generator')
    (repo / 'code_generator' / 'gen.py').write_text('2\n')
    pass_all(repo, 'update-code')  # only the update-code steps re-ran after the generator change
    (repo / 'lib' / 'a.ts').write_text('2\n')
    acts = actions(repo, 'update-generator')
    assert acts['npm run test:e2e:cy:ui'] == 'run'
    assert acts['npm run test:mention-gate'] == 'run'


def test_named_specs_are_keyed_by_their_specs(repo):
    pass_all(repo, 'update-code', specs=['cypress/e2e/b.cy.ts'])
    assert actions(repo, 'update-code', specs=['cypress/e2e/b.cy.ts'])[
        'npm run test:e2e:cy:spec -- cypress/e2e/b.cy.ts'] == 'carry'
    assert actions(repo, 'update-code', specs=['cypress/e2e/api/a.cy.ts'])[
        'npm run test:e2e:cy:spec -- cypress/e2e/api/a.cy.ts'] == 'run'


def test_alias_bridges_generate_and_cleanup_of_tracked_files(repo):
    """generate-code and cleanup rewrite tracked files (lib/site-config.ts); a recorded alias keeps passes valid."""
    pass_all(repo, 'update-code')
    clean = gp.work_tree_id(repo)
    (repo / 'lib' / 'a.ts').write_text('1\nnav entries added by generate-code\n')
    generated = gp.work_tree_id(repo)
    assert actions(repo, 'update-code')['npm run lint'] == 'run'
    gp.record_alias(repo, clean, generated)
    assert set(actions(repo, 'update-code').values()) <= {'carry', 'n/a'}
    # A spec fix on the generated tree is compared with the generated tree, not with the clean one.
    (repo / 'cypress' / 'e2e' / 'api' / 'a.cy.ts').write_text('2\n')
    acts = actions(repo, 'update-code')
    assert acts['npm run test:vitest'] == 'carry'
    assert acts['npm run test:e2e:cy:spec -- cypress/e2e/api/a.cy.ts'] == 'specs'


def test_run_records_only_a_pass_and_cleans_before_lint(repo):
    ran = []

    def executor(code):
        def run(command):
            ran.append(command)
            return 0 if command == 'npm run cleanup' else code
        return run

    (repo / '.generated-manifest.json').write_text('{}')
    assert gp.run_step(repo, 'update-code', '1', executor=executor(1)) == 1
    assert ran == ['npm run cleanup', 'npm run lint']
    assert actions(repo, 'update-code')['npm run lint'] == 'run'
    assert gp.run_step(repo, 'update-code', '1', executor=executor(0)) == 0
    assert actions(repo, 'update-code')['npm run lint'] == 'carry'


def _build_writes_output(repo: Path):
    def run(command):
        if command == gp.BUILD:
            (repo / '.generated-manifest.json').write_text('{}')
        return 0
    return run


def test_run_of_a_suite_with_only_spec_changes_runs_those_specs(repo):
    pass_all(repo, 'update-code')
    (repo / 'cypress' / 'e2e' / 'api' / 'a.cy.ts').write_text('2\n')
    ran = []
    # Steps before 5 that read the spec (lint, the scanners) run first: the run order is kept.
    for step in gp.gate_steps(repo, 'update-code'):
        if step.id == '5':
            break
        gp.run_step(repo, 'update-code', step.id, executor=_build_writes_output(repo))
    assert gp.run_step(repo, 'update-code', '5', executor=lambda c: ran.append(c) or 0) == 0
    assert ran == ['npm run test:e2e:cy:spec -- cypress/e2e/api/a.cy.ts']
    assert actions(repo, 'update-code')['npm run test:e2e:cy:api'] == 'carry'


def test_cli_plan_prints_the_table(repo):
    result = subprocess.run([sys.executable, str(SCRIPT), '--root', str(repo), 'plan', 'update-docs'],
                            capture_output=True, text=True, check=True)
    assert '| 1 | 0 | `npm run check:docs-only` | run |' in result.stdout
    assert '3 step(s) to run: 1, 3, 2' in result.stdout


# --------------------------------------------------------------------------- path-triggered fixture E2E gates

FIXTURE_SCRIPT = REPO_ROOT / 'scripts' / 'fixture_e2e_gate_applies.py'
fx = _load(FIXTURE_SCRIPT, 'fixture_e2e_gate_applies_under_test')


def _fixture_e2e_commands() -> list[str]:
    return [s.command for s in gp.gate_steps(REPO_ROOT, 'update-generator') if s.kind.conditional == 'fixture-e2e']


def test_every_fixture_e2e_gate_step_has_a_path_list():
    commands = _fixture_e2e_commands()
    assert len(commands) >= 8
    assert sorted(c.removeprefix('npm run ') for c in commands) == sorted(fx.GATES)


def test_only_cypress_suites_17_and_18_run_unconditionally_in_phase_2():
    steps = gp.gate_steps(REPO_ROOT, 'update-generator')
    unconditional = {s.id for s in steps if s.phase == 2 and s.kind.conditional is None}
    assert unconditional == {'17', '18'}


def test_every_trigger_pattern_matches_a_tracked_file():
    # A renamed template or fixture must not silently drop out of a gate's trigger list.
    tracked = _git(REPO_ROOT, 'ls-files').splitlines()
    for gate in fx.GATES:
        for pattern in fx.paths_of(gate):
            assert any(fx.matches(p, pattern) for p in tracked), f'{gate}: {pattern} matches no tracked file'


@pytest.mark.parametrize('changed,expected', [
    (['lib/dashboard/aggregate.ts'], True),
    (['code_generator/templates/dashboard_catalog.ts.jinja2'], True),
    (['code_generator/tests/fixtures/dashboard_e2e_gate/json_schema.yaml'], True),
    (['scripts/run-e2e.js'], True),                     # common machinery
    (['code_generator/templates/scheduled_task_route.ts.jinja2'], False),
    (['lib/dashboardish.ts'], False),                   # a directory prefix is not a string prefix
    ([], False),
])
def test_applies_matches_the_gate_paths(changed, expected):
    ok, _ = fx.applies(REPO_ROOT, 'test:dashboard-e2e-gate', changed=changed)
    assert ok is expected


def test_unknown_gate_fails_closed():
    assert fx.applies(REPO_ROOT, 'test:brand-new-e2e-gate', changed=[])[0] is True


@pytest.fixture
def fixture_repo(repo: Path) -> Path:
    (repo / 'scripts').mkdir(exist_ok=True)
    shutil.copy(FIXTURE_SCRIPT, repo / 'scripts' / 'fixture_e2e_gate_applies.py')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-q', '-m', 'trigger lists')
    _git(repo, 'update-ref', 'refs/remotes/origin/develop', 'HEAD')
    return repo


def test_plan_marks_untouched_fixture_e2e_gates_not_applicable(fixture_repo):
    entries = {e['command']: e for e in gp.plan(fixture_repo, 'update-generator')}
    for command in _fixture_e2e_commands():
        assert entries[command]['action'] == 'n/a', command
        assert 'fixture_e2e_gate_applies.py: no' in entries[command]['reason']
    assert entries['npm run test:e2e:cy:api']['action'] == 'run'
    assert entries['npm run test:e2e:cy:ui']['action'] == 'run'


def test_plan_runs_the_fixture_e2e_gate_whose_paths_changed(fixture_repo):
    (fixture_repo / 'lib' / 'dashboard').mkdir()
    (fixture_repo / 'lib' / 'dashboard' / 'new.ts').write_text('untracked\n')
    acts = {e['command']: e['action'] for e in gp.plan(fixture_repo, 'update-generator')}
    assert acts['npm run test:dashboard-e2e-gate'] == 'run'
    assert acts['npm run test:child-datagrid-e2e-gate'] == 'n/a'


def test_plan_runs_every_fixture_e2e_gate_without_a_base(fixture_repo):
    _git(fixture_repo, 'update-ref', '-d', 'refs/remotes/origin/develop')
    acts = {e['command']: e['action'] for e in gp.plan(fixture_repo, 'update-generator')}
    for command in _fixture_e2e_commands():
        assert acts[command] == 'run', command


def test_run_still_runs_a_not_applicable_fixture_e2e_gate(fixture_repo):
    pass_all(fixture_repo, 'update-generator')  # the steps before it in the run order have a result
    ran = []
    code = gp.run_step(fixture_repo, 'update-generator', '14h', executor=lambda cmd: ran.append(cmd) or 0)
    assert code == 0 and ran == ['npm run test:dashboard-e2e-gate']


# --------------------------------------------------------------------------- the generator's tests and fixtures

GATE_SCRIPTS = {
    'test:decimal-gate': ('check_decimal_gate_fixture.sh', 'decimal_gate'),
    'test:dashboard-e2e-gate': ('check_dashboard_e2e_gate_fixture.sh', 'dashboard_e2e_gate'),
    'test:e2e:mobile:pw': ('run_mobile_entity_playwright.sh', 'mobile_entity_e2e_gate'),
}


@pytest.fixture
def tests_repo(repo: Path) -> Path:
    package = json.loads((repo / 'package.json').read_text())
    for script, (file, fixture) in GATE_SCRIPTS.items():
        package['scripts'][script] = f'bash scripts/{file}'
        (repo / 'scripts').mkdir(exist_ok=True)
        (repo / 'scripts' / file).write_text(f'FIXTURE_DIR="code_generator/tests/fixtures/{fixture}"\n')
        (repo / 'code_generator' / 'tests' / 'fixtures' / fixture).mkdir(parents=True)
        (repo / 'code_generator' / 'tests' / 'fixtures' / fixture / 'schema.prisma').write_text('1\n')
    (repo / 'package.json').write_text(json.dumps(package))
    (repo / 'code_generator' / 'tests' / 'test_a.py').write_text('1\n')
    _git(repo, 'add', '.')
    _git(repo, 'commit', '-q', '-m', 'gate scripts')
    pass_all(repo, 'update-generator')
    return repo


def test_fixture_scripts_name_their_directories(tests_repo):
    assert gp.fixture_dirs(tests_repo, 'npm run test:decimal-gate') == {'code_generator/tests/fixtures/decimal_gate/'}
    assert gp.fixture_dirs(tests_repo, 'npm run test:no-such-gate') is None  # unknown: every fixture


def test_a_fixture_change_reruns_its_gate_and_the_whole_file_scanners_only(tests_repo):
    (tests_repo / 'code_generator' / 'tests' / 'fixtures' / 'dashboard_e2e_gate' / 'schema.prisma').write_text('2\n')
    acts = actions(tests_repo, 'update-generator')
    for command in ('npm run test:dashboard-e2e-gate', 'npm run test:pytest', gp.LINT, 'npm run test:vitest',
                    'bash scripts/semgrep_scan.sh'):
        assert acts[command] == 'run', command
    for command in ('npm run test:decimal-gate', 'npm run test:e2e:mobile:pw', gp.BUILD, 'npm run test:e2e:cy:api',
                    'npm run test:e2e:cy:ui', 'npm run check:generated'):
        assert acts[command] == 'carry', command
    # A gate whose script names no fixture directory (here: no script at all) reads every one (fail closed).
    assert acts['npm run test:mention-gate'] == 'run'


def test_a_fixture_the_mobile_suite_names_reruns_it(tests_repo):
    (tests_repo / 'code_generator' / 'tests' / 'fixtures' / 'mobile_entity_e2e_gate' / 'schema.prisma').write_text('2\n')
    assert actions(tests_repo, 'update-generator')['npm run test:e2e:mobile:pw'] == 'run'


def test_a_pytest_module_change_reruns_no_build_and_no_fixture_gate(tests_repo):
    (tests_repo / 'code_generator' / 'tests' / 'test_a.py').write_text('2\n')
    acts = actions(tests_repo, 'update-generator')
    assert acts['npm run test:pytest'] == 'run'
    assert acts[gp.BUILD] == 'carry' and acts['npm run test:e2e:cy:ui'] == 'carry'
    assert acts['npm run test:dashboard-e2e-gate'] == 'carry' and acts['npm run test:decimal-gate'] == 'carry'


# --------------------------------------------------------------------------- one gate run at a time, in run order

def test_a_step_is_refused_while_another_runs(repo):
    inner = []

    def executor(command):
        inner.append(gp.run_step(repo, 'update-code', '1', executor=lambda c: 0))
        return 0

    assert gp.run_step(repo, 'update-code', '1', executor=executor) == 0
    assert inner == [gp.NOT_RUN]
    assert gp.running_step(repo) is None


def test_a_later_step_waits_for_the_earlier_ones_on_this_tree(repo):
    ran = []
    assert gp.run_step(repo, 'update-code', '3', executor=lambda c: ran.append(c) or 0) == gp.NOT_RUN
    assert ran == []
    # Failed on this tree counts as a result: the rest of the phase may go on.
    assert gp.run_step(repo, 'update-code', '1', executor=lambda c: 1) == 1
    second = gp.gate_steps(repo, 'update-code')[1].id
    assert gp.run_step(repo, 'update-code', second, executor=lambda c: ran.append(c) or 0) == 0
    # After a fix the tree is new: the gate starts again from its first step ...
    (repo / 'lib' / 'a.ts').write_text('fix\n')
    third = gp.gate_steps(repo, 'update-code')[2].id
    assert gp.run_step(repo, 'update-code', third, executor=lambda c: 0) == gp.NOT_RUN
    # ... except that the step that failed may be checked on its own.
    assert gp.run_step(repo, 'update-code', '1', executor=lambda c: 0) == 0


def test_a_failed_step_that_stops_later_phases_refuses_them(repo):
    tree = gp.work_tree_id(repo)
    for entry in gp.plan(repo, 'update-generator', check_paths=False):
        if entry['phase'] == 0:
            record = gp.record_failure if entry['command'] == 'npm run test:decimal-gate' else gp.record_pass
            record(repo, entry['key'], tree)
    pytest_step = next(s.id for s in gp.gate_steps(repo, 'update-generator') if s.command == 'npm run test:pytest')
    problem = gp.run_order_problem(repo, 'update-generator', pytest_step)
    assert problem and 'stops later phases' in problem


def test_files_changed_while_a_step_ran_record_nothing(repo):
    def edit(command):
        (repo / 'lib' / 'a.ts').write_text('edited meanwhile\n')
        return 0

    assert gp.run_step(repo, 'update-code', '1', executor=edit) == gp.NOT_RUN
    ledger = gp.read_ledger(repo)
    assert gp.LINT not in ledger['passes'] and gp.LINT not in ledger['failures']


def test_a_change_the_step_does_not_read_still_records(repo):
    def edit_docs(command):
        (repo / 'docs' / 'knowledge' / 'x.md').write_text('report\n')
        return 0

    assert gp.run_step(repo, 'update-code', '1', executor=edit_docs) == 0
    assert gp.LINT in gp.read_ledger(repo)['passes']


def test_what_the_build_writes_is_not_a_change_of_its_inputs(repo):
    pass_all(repo, 'update-code')
    (repo / 'lib' / 'site-config.ts').write_text('before\n')
    _git(repo, 'add', '.')
    (repo / 'lib' / 'a.ts').write_text('change\n')
    gp.run_step(repo, 'update-code', '1', executor=lambda c: 0)
    build = next(s.id for s in gp.gate_steps(repo, 'update-code') if s.command == gp.BUILD)
    for step in gp.gate_steps(repo, 'update-code'):
        if step.id == build:
            break
        if step.id != '1':
            assert gp.run_step(repo, 'update-code', step.id, executor=lambda c: 0) == 0

    def generate(command):
        (repo / 'lib' / 'site-config.ts').write_text('regenerated\n')
        (repo / 'lib' / 'gen.ts').write_text('generated\n')
        (repo / '.generated-manifest.json').write_text(json.dumps({'files': [{'path': 'lib/gen.ts'}]}))
        return 0

    assert gp.run_step(repo, 'update-code', build, executor=generate) == 0


def test_stop_ends_the_running_step_and_waits_for_the_fix(repo):
    holder = subprocess.Popen([sys.executable, '-c', f"""
import importlib.util, subprocess, sys
spec = importlib.util.spec_from_file_location('gp', {str(SCRIPT)!r})
gp = importlib.util.module_from_spec(spec); spec.loader.exec_module(gp)
from pathlib import Path
root = Path({str(repo)!r})
def run(command):
    proc = subprocess.Popen(['sleep', '60'], start_new_session=True)
    info = gp._read_json(gp._hooks_dir(root) / 'gate-run.json')
    gp._write_running(root, {{**info, 'pgid': proc.pid}})
    print('started', flush=True)
    return proc.wait()
sys.exit(gp.run_step(root, 'update-code', '1', executor=run))
"""], stdout=subprocess.PIPE, text=True)
    while holder.stdout.readline().strip() != 'started':
        pass
    assert gp.running_step(repo)['step'] == '1'
    assert gp.stop_run(repo, grace=5) == 0
    assert holder.wait(timeout=20) == gp.NOT_RUN
    assert gp.running_step(repo) is None
    assert gp.run_step(repo, 'update-code', '1', executor=lambda c: 0) == gp.NOT_RUN  # no change yet
    (repo / 'lib' / 'a.ts').write_text('fix\n')
    assert gp.run_step(repo, 'update-code', '1', executor=lambda c: 0) == 0


def test_stop_clear_allows_runs_without_a_change(repo):
    gp.stop_run(repo)
    assert gp.run_step(repo, 'update-code', '1', executor=lambda c: 0) == gp.NOT_RUN
    gp.stop_run(repo, clear=True)
    assert gp.run_step(repo, 'update-code', '1', executor=lambda c: 0) == 0


# --------------------------------------------------------------------------- Stop hook

def hook(repo: Path, command: str, payload: dict):
    env = {'CLAUDE_PROJECT_DIR': str(repo), 'PATH': '/usr/bin:/bin'}
    return subprocess.run([sys.executable, str(HOOKS), command], input=json.dumps(payload),
                          capture_output=True, text=True, env=env, check=False)


@pytest.fixture
def hook_repo(repo: Path) -> Path:
    (repo / 'scripts').mkdir(exist_ok=True)
    shutil.copy(SCRIPT, repo / 'scripts' / 'gate_plan.py')
    return repo


def test_gate_verify_blocks_a_gate_task_with_steps_to_run(hook_repo):
    hook(hook_repo, 'gate-task', {'session_id': 's', 'prompt': '<command-name>/update-docs</command-name>'})
    result = hook(hook_repo, 'gate-verify', {'session_id': 's'})
    out = json.loads(result.stdout)
    assert out['decision'] == 'block'
    assert 'npm run check:docs-only' in out['reason']
    # Blocks once: the next stop goes through.
    assert hook(hook_repo, 'gate-verify', {'session_id': 's', 'stop_hook_active': True}).stdout == ''


def test_gate_verify_passes_when_the_ledger_covers_the_tree(hook_repo):
    hook(hook_repo, 'gate-task', {'session_id': 's', 'prompt': 'This is an **update-docs** task.'})
    pass_all(hook_repo, 'update-docs')
    assert hook(hook_repo, 'gate-verify', {'session_id': 's'}).stdout == ''


def _edit(repo: Path, rel: str) -> dict:
    return {'tool_name': 'Edit', 'tool_input': {'file_path': str(repo / rel)}}


def test_guard_gate_run_blocks_an_edit_of_what_the_running_step_reads(hook_repo):
    results = {}

    def executor(command):
        results['code'] = hook(hook_repo, 'guard-gate-run', _edit(hook_repo, 'code_generator/gen.py'))
        results['docs'] = hook(hook_repo, 'guard-gate-run', _edit(hook_repo, 'docs/knowledge/x.md'))
        return 0

    assert gp.run_step(hook_repo, 'update-code', '1', executor=executor) == 0
    assert results['code'].returncode == 2 and 'gate_plan.py stop' in results['code'].stderr
    assert results['docs'].returncode == 0  # lint does not read docs
    assert hook(hook_repo, 'guard-gate-run', _edit(hook_repo, 'code_generator/gen.py')).returncode == 0  # none runs


def test_a_follow_up_prompt_ends_the_gate_check(hook_repo):
    hook(hook_repo, 'gate-task', {'session_id': 's', 'prompt': '/update-code fix it'})
    hook(hook_repo, 'gate-task', {'session_id': 's', 'prompt': 'commit it'})
    assert hook(hook_repo, 'gate-verify', {'session_id': 's'}).stdout == ''
