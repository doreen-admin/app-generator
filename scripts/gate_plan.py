#!/usr/bin/env python3
"""Completion-gate ledger: which gate steps must run on the current work tree.

    python3 scripts/gate_plan.py plan <type> [--specs <spec> ...] [--json]
    python3 scripts/gate_plan.py run <type> <step-id> [-- <spec> ...]
    python3 scripts/gate_plan.py stop [--clear]
    python3 scripts/gate_plan.py tree

`<type>` is a task type with a `## Completion gate` in `.claude/commands/<type>.md` (generate-schema,
update-generator, add-component, update-code, update-docs). That section stays the source of the steps and of
their run order (its "Run order" block). This script adds three things (Issue #1451,
docs/knowledge/gate-reverification.md):

* `run` runs one step as written there and, when it passes, records in the ledger the work tree it ran on.
  It runs `npm run cleanup` before lint when generated output is present (lint runs on an ungenerated tree).
* `plan` says, for every step of the type's gate, whether it must run on the current tree or whether an
  earlier pass carries over. A pass carries over only when no file changed since it in a layer the step
  reads (LAYERS / STEP_KINDS below). An unknown path counts as the generator layer, which every step reads,
  so a path missing from the table makes everything run again, never less.
* The columns `needs` and `stops later phases` that gate-runner uses to keep going after a failure.
* One gate run at a time, in run order, on one work tree (docs/knowledge/gate-reverification.md "A gate run
  and a fix"): `run` refuses (exit 75, nothing run) while another step runs, while the gate is stopped
  (`stop`), and when an earlier step of the run order has no result on the current tree; a step whose
  inputs changed while it ran records nothing. `stop` ends the running step so a fix can start.

The ledger is `<git dir>/claude-hooks/gate-ledger.json`:
{"passes": {command: {"tree": <tree id>, "at": <ISO time>}}, "failures": {command: {"tree": .., "at": ..}},
 "aliases": {tree id: equivalent tree id}}. A command's failure is kept until it next passes.
Keys are the commands, so a pass is shared by every task type whose gate has the same command. A tree id is
`git write-tree` of the work tree (tracked and untracked, not ignored files) built in a temporary index; the
real index is never touched. An alias records that a successful `npm run cleanup` (before lint) or
`npm run test:e2e:build` turned one tree into the other (see record_alias).

Standard library only: the Stop hook in .claude/hooks/project_hooks.py imports it with the system python3.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TASK_TYPES = ('generate-schema', 'update-generator', 'add-component', 'update-code', 'update-docs')

# --------------------------------------------------------------------------- layers

G, C, S, T, D = 'generator', 'code', 'cypress-support', 'cypress-spec', 'docs'
# The generator's own tests and their fixtures: read by pytest and the tools that scan every file, and, a
# fixture directory at a time, by the fixture gates and the mobile suite that name it (fixture_dirs()).
F = 'generator-tests'
ALL_LAYERS = frozenset({G, C, S, T, D, F})

# First match wins. A path that matches nothing is in the generator layer (fail closed).
LAYERS: list[tuple[str, str]] = [
    # update-docs scope (scripts/check_docs_only_change.sh, generator profile); consumer commands are code.
    ('docs/consumer-commands/**', C),
    ('docs/**', D),
    ('README.md', D),
    ('README_ja.md', D),
    ('CHANGELOG.md', D),
    ('CLAUDE.md', D),
    ('LICENSE', D),
    # Nothing outside pytest imports a module from here; the gate scripts read a fixture directory by name.
    ('code_generator/tests/**', F),
    # Hand-written Cypress specs, and what every Cypress run loads.
    ('cypress/e2e/**', T),
    ('cypress/**', S),
    ('cypress.config.ts', S),
    # Hand-written application code and its unit tests, agent instructions.
    ('lib/**', C),
    ('components/**', C),
    ('app/**', C),
    ('messages/**', C),
    ('i18n/**', C),
    ('public/**', C),
    ('content/**', C),
    ('test/**', C),
    ('prisma/sql/**', C),
    ('auth.ts', C),
    ('auth.*.test.ts', C),
    ('auth.test.ts', C),
    ('proxy.ts', C),
    ('instrumentation.ts', C),
    ('mdx-components.tsx', C),
    ('.claude/**', C),
    ('.codex/**', C),
    ('AGENTS.md', C),
]


def layer_of(path: str) -> str:
    for pattern, layer in LAYERS:
        if pattern.endswith('/**'):
            if path.startswith(pattern[:-2]):
                return layer
        elif fnmatch.fnmatchcase(path, pattern):
            return layer
    return G


# --------------------------------------------------------------------------- steps

class Kind:
    """What a gate command reads (layers), what it needs, and how its failure is treated."""

    def __init__(self, name: str, layers, *, needs_build: bool = False, generator_class: bool = False,
                 suite: str | None = None, conditional: str | None = None, fixtures: str | None = None):
        self.name = name
        # fixtures: 'all' = reads every file under code_generator/tests/ (layer F); 'named' = only the fixture
        # directories its script names (fixture_dirs(); every file when it names none); None = none of them.
        self.fixtures = fixtures
        self.layers = frozenset(layers) | ({F} if fixtures else frozenset())
        self.needs_build = needs_build
        # A failure here most likely leads to a generator fix, which invalidates every later step.
        self.generator_class = generator_class
        # npm script whose --spec glob selects the Cypress specs this suite runs.
        self.suite = suite
        self.conditional = conditional


BUILD = 'npm run test:e2e:build'
LINT = 'npm run lint'
SPEC_STEP = 'npm run test:e2e:cy:spec -- <spec> [<spec> ...]'

STEP_KINDS: dict[str, Kind] = {
    LINT: Kind('lint', {G, C, S, T}, fixtures='all'),  # eslint covers code_generator/**
    'npm run test:pytest': Kind('pytest', ALL_LAYERS, generator_class=True, fixtures='all'),
    'npm run test:vitest': Kind('vitest', {G, C}, fixtures='all'),  # default include: every *.test.ts
    BUILD: Kind('build', {G, C}, generator_class=True),
    'npm run check:generated': Kind('check:generated', {G, C}, needs_build=True, generator_class=True),
    'npm run check:security-matrix': Kind('check:security-matrix', {G, C, S, T}, needs_build=True),
    'npm run check:handwritten-routes': Kind('check:handwritten-routes', {G, C}),
    'bash scripts/semgrep_scan.sh': Kind('semgrep', {G, C, S, T}, fixtures='all'),
    'npm audit --omit=dev --audit-level=high': Kind('npm audit', {G, C}),
    'pip-audit -r requirements.txt': Kind('pip-audit', {G}),
    'npm run check:readme-sync': Kind('readme-sync', ALL_LAYERS, fixtures='all'),
    'npm run check:docs-only': Kind('docs-only', ALL_LAYERS, fixtures='all'),
    'npm run test:e2e:cy:api': Kind('cypress api', {G, C, S, T}, needs_build=True, suite='test:e2e:cy:api'),
    # D3 of the design: a fix in hand-written code only re-runs the update-code gate; CI runs the UI suite.
    'npm run test:e2e:cy:ui': Kind('cypress ui', {G, S, T}, needs_build=True, suite='test:e2e:cy:ui'),
    SPEC_STEP: Kind('named specs', {G, C, S, T}, needs_build=True, conditional='named-specs'),
    'npm run test:e2e:mobile:pw': Kind('mobile playwright', {G}, conditional='mobile', fixtures='named'),
}

TSC_FIXTURE_RE = re.compile(r'^npm run test:[a-z-]+-gate(?:-[a-z-]+)?$')
E2E_FIXTURE_RE = re.compile(r'^npm run test:(?:[a-z-]+-e2e-gate|leak-canary-gate)$')


def kind_of(command: str) -> Kind:
    if command in STEP_KINDS:
        return STEP_KINDS[command]
    if E2E_FIXTURE_RE.match(command):
        # Builds its own app from a copy of the work tree and runs Cypress with cypress/support from it.
        # Path-triggered: n/a unless the change touches its paths (scripts/fixture_e2e_gate_applies.py).
        return Kind('fixture e2e gate', {G, S}, conditional='fixture-e2e', fixtures='named')
    if TSC_FIXTURE_RE.match(command):
        return Kind('fixture tsc gate', {G}, generator_class=True, fixtures='named')
    raise KeyError(f'unknown gate command {command!r}: add it to STEP_KINDS in scripts/gate_plan.py')


FIXTURE_REF_RE = re.compile(r'code_generator/tests/fixtures/([A-Za-z0-9_-]+)')
SCRIPT_REF_RE = re.compile(r'\bscripts/[\w./-]+\.(?:sh|py|js|mjs)\b')


def fixture_dirs(root: Path, command: str) -> set[str] | None:
    """Fixture directories (`code_generator/tests/fixtures/<name>/`) the scripts behind `command` name.

    None (= every file of layer F) when the command is not an npm script that runs a script file naming a
    fixture directory: a directory the script builds from a variable would otherwise be missed.
    """
    if not command.startswith('npm run '):
        return None
    try:
        scripts = json.loads((root / 'package.json').read_text(encoding='utf-8')).get('scripts', {})
    except (OSError, ValueError):
        return None
    found: set[str] = set()
    for ref in SCRIPT_REF_RE.findall(scripts.get(command.removeprefix('npm run ').split()[0], '')):
        try:
            text = (root / ref).read_text(encoding='utf-8')
        except OSError:
            continue
        found.update(f'code_generator/tests/fixtures/{name}/' for name in FIXTURE_REF_RE.findall(text))
    return found or None


def step_reads(root: Path, command: str, path: str, kind: Kind | None = None) -> bool:
    """Whether a change of `path` can change the outcome of the gate step `command`."""
    kind = kind or kind_of(command)
    layer = layer_of(path)
    if layer not in kind.layers:
        return False
    if layer == F and kind.fixtures == 'named':
        dirs = fixture_dirs(root, command)
        return dirs is None or path.startswith(tuple(dirs))
    return True


class Step:
    def __init__(self, step_id: str, command: str, phase: int):
        self.id = step_id
        self.command = command
        self.phase = phase
        self.kind = kind_of(command)


STEP_RE = re.compile(r'^(\d+[a-z]?)\. `([^`]+)`')
PHASE_RE = re.compile(r'^- Phase (\d)\b[^:]*:\s*(.+)$')


def gate_steps(root: Path, task_type: str) -> list[Step]:
    """The steps of `.claude/commands/<type>.md`, in its Run order."""
    if task_type not in TASK_TYPES:
        raise ValueError(f'unknown task type {task_type!r}; one of {", ".join(TASK_TYPES)}')
    text = (root / '.claude' / 'commands' / f'{task_type}.md').read_text(encoding='utf-8')
    section = text.split('## Completion gate', 1)[1]
    section = re.split(r'^## ', section, maxsplit=1, flags=re.M)[0]
    if '### Run order' not in section:
        raise ValueError(f'{task_type}.md: no "### Run order" block in the Completion gate')
    # The step list is the numbered list before "### Run order"; numbered lists in the notes after it are prose.
    step_list, run_order = section.split('### Run order', 1)
    commands: dict[str, str] = {}
    order: list[tuple[str, int]] = []
    for line in step_list.splitlines():
        m = STEP_RE.match(line)
        if m:
            commands[m.group(1)] = m.group(2)
    for line in run_order.splitlines():
        m = PHASE_RE.match(line)
        if m:
            order.extend((i.strip(), int(m.group(1))) for i in m.group(2).split(',') if i.strip())
    ids = [i for i, _ in order]
    if sorted(ids) != sorted(commands) or len(set(ids)) != len(ids):
        raise ValueError(f'{task_type}.md: the Run order must list every step exactly once '
                         f'(steps {sorted(commands)}, run order {ids})')
    return [Step(i, commands[i], phase) for i, phase in order]


# --------------------------------------------------------------------------- git and the ledger

def git(root: Path, *args: str, env: dict | None = None) -> str:
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=False,
                            env=env)
    if result.returncode != 0:
        raise RuntimeError(f'git {" ".join(args)}: {result.stderr.strip()}')
    return result.stdout


def git_dir(root: Path) -> Path:
    return Path(git(root, 'rev-parse', '--path-format=absolute', '--git-dir').strip())


def work_tree_id(root: Path) -> str:
    """Tree id of the work tree: tracked and untracked files that are not ignored."""
    gdir = git_dir(root)
    with tempfile.TemporaryDirectory(dir=gdir) as tmp:
        index = Path(tmp) / 'index'
        if (gdir / 'index').exists():
            # Copy, so that tracked files matching .gitignore stay in the tree. An index older than every entry
            # makes git treat each entry as racy and compare contents: otherwise a same-size edit within the
            # second of the last stat would keep the old blob.
            shutil.copyfile(gdir / 'index', index)
            os.utime(index, (1, 1))  # not 0: git skips the racy check for a zero timestamp
        env = {**os.environ, 'GIT_INDEX_FILE': str(index)}
        git(root, 'add', '-A', env=env)
        return git(root, 'write-tree', env=env).strip()


def changed_paths(root: Path, old: str, new: str) -> list[str] | None:
    """Paths that differ between two trees; None when the old tree is gone (pruned)."""
    try:
        out = git(root, 'diff', '--name-only', '--no-renames', '-z', old, new)
    except RuntimeError:
        return None
    return [p for p in out.split('\0') if p]


def ledger_path(root: Path) -> Path:
    return git_dir(root) / 'claude-hooks' / 'gate-ledger.json'


def read_ledger(root: Path) -> dict:
    try:
        ledger = json.loads(ledger_path(root).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        ledger = {}
    ledger.setdefault('passes', {})
    ledger.setdefault('failures', {})
    ledger.setdefault('aliases', {})
    return ledger


@contextlib.contextmanager
def _updating(root: Path):
    """Read-modify-write of the ledger under an exclusive lock."""
    import fcntl
    path = ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix('.lock'), 'w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        ledger = read_ledger(root)
        yield ledger
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(ledger, indent=1, sort_keys=True), encoding='utf-8')
        tmp.replace(path)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')


def record_pass(root: Path, key: str, tree: str) -> None:
    with _updating(root) as ledger:
        ledger['passes'][key] = {'tree': tree, 'at': _now()}
        ledger['failures'].pop(key, None)


def record_failure(root: Path, key: str, tree: str) -> None:
    """The step ran on `tree` and failed: later steps of the run order may run on that tree (run_order_problem)."""
    with _updating(root) as ledger:
        ledger['failures'][key] = {'tree': tree, 'at': _now()}


def canonical(ledger: dict, tree: str) -> str:
    seen = set()
    while tree in ledger['aliases'] and tree not in seen:
        seen.add(tree)
        tree = ledger['aliases'][tree]
    return tree


def record_alias(root: Path, before: str, after: str) -> None:
    """`after` is `before` with generator output added or removed (generate-code or cleanup succeeded).

    Generator output is derived from files of the generator layer, so the two trees are equivalent for every
    step. Tracked files the generator rewrites (lib/site-config.ts, app/[locale]/@sidebar/page.tsx,
    cypress/support/generated-tasks.ts, ...) differ between them; without the alias, every pass recorded on
    the ungenerated tree (lint) would look stale on the generated one and the reverse.
    """
    if before == after:
        return
    with _updating(root) as ledger:
        target = canonical(ledger, before)
        if canonical(ledger, after) != target:
            ledger['aliases'][after] = target


def equivalents(ledger: dict, tree: str) -> list[str]:
    root = canonical(ledger, tree)
    return [root] + [t for t in ledger['aliases'] if canonical(ledger, t) == root]


# --------------------------------------------------------------------------- planning

def suite_globs(root: Path, script: str) -> list[str]:
    scripts = json.loads((root / 'package.json').read_text(encoding='utf-8'))['scripts']
    m = re.search(r'--spec \\?"([^"\\]+)\\?"', scripts.get(script, ''))
    return m.group(1).split(',') if m else []


def glob_match(path: str, glob: str) -> bool:
    # Cypress globs: `*` does not cross `/`, `**` does.
    pattern = re.escape(glob).replace(r'\*\*', '.*').replace(r'\*', '[^/]*')
    return re.fullmatch(pattern, path) is not None


def spec_key(specs: list[str]) -> str:
    return SPEC_STEP.split(' -- ')[0] + ' -- ' + ' '.join(sorted(specs))


def closest_diff(root: Path, ledger: dict, old: str, new: str) -> list[str] | None:
    """The shortest change list from any tree equivalent to `old` to any tree equivalent to `new`."""
    best = None
    for a in equivalents(ledger, old):
        for b in equivalents(ledger, new):
            paths = changed_paths(root, a, b)
            if paths is not None and (best is None or len(paths) < len(best)):
                best = paths
    return best


def mobile_applies(root: Path) -> bool:
    script = root / 'scripts' / 'mobile_pw_gate_applies.sh'
    if not script.exists():
        return True
    out = subprocess.run(['bash', str(script)], cwd=root, capture_output=True, text=True, check=False).stdout
    return out.strip().splitlines()[-1:] != ['no']


def _fixture_module(root: Path):
    script = root / 'scripts' / 'fixture_e2e_gate_applies.py'
    if not script.exists():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location('fixture_e2e_gate_applies', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FixtureGates:
    """Whether each fixture E2E gate applies (scripts/fixture_e2e_gate_applies.py); diffs once, fails closed."""

    def __init__(self, root: Path):
        self.root = root
        self.module = _fixture_module(root)
        self.changed = self.module.changed_paths(root) if self.module else None

    def applies(self, command: str) -> tuple[bool, str]:
        if self.module is None:
            return True, 'scripts/fixture_e2e_gate_applies.py missing (fail closed)'
        if self.changed is None:
            return True, f'cannot diff against {self.module.DEFAULT_BASE} (fail closed)'
        return self.module.applies(self.root, command.removeprefix('npm run '), changed=self.changed)


def plan(root: Path, task_type: str, specs: list[str] | None = None, *, check_paths: bool = True) -> list[dict]:
    """One entry per step: {id, phase, command, action, reason, needs, stops_later, key, specs}.

    action: run | specs (run only the listed specs of the suite) | carry | n/a.
    check_paths=False treats the path-triggered steps (mobile, fixture E2E gates) as applying.
    """
    steps = gate_steps(root, task_type)
    ledger = read_ledger(root)
    tree = work_tree_id(root)
    diffs: dict[str, list[str] | None] = {}
    fixture_gates: _FixtureGates | None = None
    entries = []
    for step in steps:
        kind = step.kind
        entry = {'id': step.id, 'phase': step.phase, 'command': step.command, 'kind': kind.name,
                 'needs': 'build' if kind.needs_build else '', 'stops_later': kind.generator_class,
                 'key': step.command, 'specs': []}
        entries.append(entry)
        if kind.conditional == 'named-specs':
            if not specs:
                entry.update(action='n/a', reason='no named specs')
                continue
            entry['key'] = spec_key(specs)
            entry['specs'] = sorted(specs)
        if kind.conditional == 'mobile' and check_paths and not mobile_applies(root):
            entry.update(action='n/a', reason='scripts/mobile_pw_gate_applies.sh: no')
            continue
        if kind.conditional == 'fixture-e2e' and check_paths:
            if fixture_gates is None:
                fixture_gates = _FixtureGates(root)
            ok, why = fixture_gates.applies(step.command)
            if not ok:
                entry.update(action='n/a', reason=f'scripts/fixture_e2e_gate_applies.py: no ({why})')
                continue
        record = ledger['passes'].get(entry['key'])
        if not record:
            entry.update(action='run', reason='no recorded pass')
            continue
        if canonical(ledger, record['tree']) == canonical(ledger, tree):
            entry.update(action='carry', reason=f'passed on this tree ({record["at"]})')
            continue
        if record['tree'] not in diffs:
            diffs[record['tree']] = closest_diff(root, ledger, record['tree'], tree)
        paths = diffs[record['tree']]
        if paths is None:
            entry.update(action='run', reason='the recorded tree no longer exists')
            continue
        globs = suite_globs(root, kind.suite) if kind.suite else []
        relevant, spec_only = [], []
        for path in paths:
            layer = layer_of(path)
            if not step_reads(root, step.command, path, kind):
                continue
            if layer == T and kind.suite:
                if any(glob_match(path, g) for g in globs):
                    spec_only.append(path)
                continue
            relevant.append(path)
        if relevant:
            shown = ', '.join(relevant[:3]) + (f' (+{len(relevant) - 3})' if len(relevant) > 3 else '')
            entry.update(action='run', reason=f'changed since its pass: {shown}')
        elif spec_only:
            existing = [p for p in spec_only if (root / p).is_file()]
            if existing:
                entry.update(action='specs', specs=existing,
                             reason=f'only these specs changed since its pass: {", ".join(existing)}')
            else:
                entry.update(action='carry', reason='only deleted specs changed since its pass')
        else:
            entry.update(action='carry', reason=f'nothing it reads changed since its pass ({record["at"]})')

    # A step that runs against the build needs generated output from the current tree: lint wipes it
    # (npm run cleanup), and a checkout may not have it at all.
    runs = {e['id'] for e in entries if e['action'] in ('run', 'specs')}
    build_users = [e for e in entries if e['needs'] == 'build' and e['id'] in runs]
    lint_runs = any(e['command'] == LINT and e['id'] in runs for e in entries)
    has_generated = (root / '.generated-manifest.json').exists()
    for e in entries:
        if e['command'] == BUILD and e['action'] == 'carry' and build_users and (lint_runs or not has_generated):
            e.update(action='run', reason='prerequisite of ' + ', '.join(u['id'] for u in build_users)
                     + (' (lint runs npm run cleanup first)' if lint_runs else ' (no generated output)'))
    return entries


def pending(entries: list[dict]) -> list[dict]:
    return [e for e in entries if e['action'] in ('run', 'specs')]


# --------------------------------------------------------------------------- run

def command_for(entry: dict) -> str:
    if entry['specs']:
        return 'npm run test:e2e:cy:spec -- ' + ' '.join(entry['specs'])
    return entry['command']


# Exit code of `run` when it ran nothing or recorded nothing for a reason other than a failing command:
# another step is running, the gate is stopped, the run order is not kept, or the inputs changed meanwhile.
NOT_RUN = 75

# Tracked files generate-code rewrites without listing them in .generated-manifest.json (cleanup.py restores
# them); with the manifest, what a successful build may change in the work tree.
GENERATOR_REWRITTEN = ('lib/site-config.ts', 'app/[locale]/@sidebar/page.tsx', 'cypress/support/generated-tasks.ts')


def _hooks_dir(root: Path) -> Path:
    path = git_dir(root) / 'claude-hooks'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def running_step(root: Path) -> dict | None:
    """The step a `run` is executing now ({pid, pgid, type, step, command, tree, started}), or None."""
    import fcntl
    hooks = _hooks_dir(root)
    with open(hooks / 'gate-run.lock', 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _read_json(hooks / 'gate-run.json') or {'step': '?', 'command': '?'}
        fcntl.flock(handle, fcntl.LOCK_UN)
    return None


@contextlib.contextmanager
def _run_lock(root: Path):
    """Exclusive for the whole `run`: yields False when another run holds it. The kernel drops the lock with
    the process, so a killed run leaves none behind."""
    import fcntl
    hooks = _hooks_dir(root)
    with open(hooks / 'gate-run.lock', 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            (hooks / 'gate-run.json').unlink(missing_ok=True)


def _write_running(root: Path, info: dict) -> None:
    (_hooks_dir(root) / 'gate-run.json').write_text(json.dumps(info), encoding='utf-8')


def halt_path(root: Path) -> Path:
    return _hooks_dir(root) / 'gate-halt.json'


def stop_run(root: Path, *, clear: bool = False, grace: float = 10.0) -> int:
    """Stop the gate: end the running step (its whole process group) and refuse further `run`s until the work
    tree changes (the fix) or `stop --clear`."""
    if clear:
        halt_path(root).unlink(missing_ok=True)
        print('gate_plan: gate no longer stopped')
        return 0
    ledger = read_ledger(root)
    halt_path(root).write_text(json.dumps({'tree': canonical(ledger, work_tree_id(root)), 'at': _now()}),
                               encoding='utf-8')
    info = running_step(root)
    if info and info.get('pgid'):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(info['pgid'], sig)
            deadline = time.monotonic() + grace
            while running_step(root) and time.monotonic() < deadline:
                time.sleep(0.2)
            if not running_step(root):
                break
        print(f'gate_plan: stopped step {info.get("step")} ({info.get("command")})')
    elif info:
        print(f'gate_plan: step {info.get("step")} is running without a process group to signal (pid '
              f'{info.get("pid")}); stop it by hand', file=sys.stderr)
    else:
        print('gate_plan: no step was running')
    print('gate_plan: further runs are refused until the work tree changes (the fix) or `stop --clear`; '
          'then run the steps `plan` lists, in run order')
    return 0


def _halted(root: Path, tree: str) -> str | None:
    halt = _read_json(halt_path(root))
    if not halt:
        return None
    if halt.get('tree') == canonical(read_ledger(root), tree):
        return halt.get('at', '?')
    halt_path(root).unlink(missing_ok=True)  # the tree changed since: the fix is in, the run order applies
    return None


def run_order_problem(root: Path, task_type: str, step_id: str, specs: list[str] | None = None) -> str | None:
    """Why `step_id` may not run now, or None.

    A step may run when every step before it in the run order has a result on the current tree: carried over,
    n/a, failed on this tree, or blocked by a failed build. After a fix the tree is new, so the gate starts
    again from its first step instead of going on with the steps the old run had queued. A step whose last
    result is a failure may always run again: that is how a fix of that step is checked. A step of a later
    phase may not run after a step marked `stops later phases` failed on this tree.
    """
    entries = plan(root, task_type, specs)
    ledger = read_ledger(root)
    tree = canonical(ledger, work_tree_id(root))
    target = next(e for e in entries if e['id'] == step_id)
    if target['key'] in ledger['failures']:
        return None

    def failed_here(entry: dict) -> bool:
        record = ledger['failures'].get(entry['key'])
        return bool(record) and canonical(ledger, record['tree']) == tree

    build_failed = any(e['command'] == BUILD and failed_here(e) for e in entries)
    missing, stopped = [], []
    for entry in entries[:entries.index(target)]:
        if entry['action'] not in ('run', 'specs'):
            continue
        if failed_here(entry):
            if entry['stops_later'] and entry['phase'] < target['phase']:
                stopped.append(entry['id'])
            continue
        if entry['needs'] == 'build' and build_failed:
            continue
        missing.append(entry['id'])
    if stopped:
        return (f'step {", ".join(stopped)} failed on this work tree and stops later phases; fix it, then run '
                f'the steps `python3 scripts/gate_plan.py plan {task_type}` lists, in run order')
    if missing:
        return (f'steps before {step_id} in the run order have no result on this work tree: '
                f'{", ".join(missing[:10])}{" ..." if len(missing) > 10 else ""}. After a change the gate starts '
                f'again from its first step: run them first (`python3 scripts/gate_plan.py plan {task_type}`)')
    return None


def _changed_inputs(root: Path, command: str, before: str, after: str) -> list[str]:
    """Paths `command` reads that changed while it ran (what a build writes excepted)."""
    if before == after:
        return []
    paths = changed_paths(root, before, after) or []
    if command == BUILD:
        manifest = _read_json(root / '.generated-manifest.json') or {}
        written = {f.get('path') for f in manifest.get('files', [])} | set(GENERATOR_REWRITTEN)
        paths = [p for p in paths if p not in written and not p.startswith('messages/')]
    return [p for p in paths if step_reads(root, command, p)]


def _default_executor(root: Path):
    def execute(command: str) -> int:
        # Its own session, so `stop` can end the step with everything it started (servers, Cypress, docker).
        proc = subprocess.Popen(command, shell=True, cwd=root, start_new_session=True)
        info = _read_json(_hooks_dir(root) / 'gate-run.json')
        if info is not None:
            _write_running(root, {**info, 'pgid': proc.pid})
        return proc.wait()
    return execute


def run_step(root: Path, task_type: str, step_id: str, specs: list[str] | None = None, *, executor=None) -> int:
    """Run one step as the plan says (the whole step, or only the changed specs of a suite) and record the
    result. Refuses with NOT_RUN as described in run_order_problem(), _halted() and _run_lock()."""
    with _run_lock(root) as locked:
        if not locked:
            info = running_step(root) or {}
            print(f'gate_plan: refused: step {info.get("step", "?")} ({info.get("command", "?")}) is running '
                  f'since {info.get("started", "?")}; one gate step at a time (`python3 scripts/gate_plan.py '
                  f'stop` ends it)', file=sys.stderr)
            return NOT_RUN
        return _run_step_locked(root, task_type, step_id, specs, executor)


def _run_step_locked(root, task_type, step_id, specs, executor) -> int:
    entries = plan(root, task_type, specs, check_paths=False)
    entry = next((e for e in entries if e['id'] == step_id), None)
    if entry is None:
        print(f'gate_plan: {task_type} has no step {step_id}', file=sys.stderr)
        return 2
    if entry['kind'] == 'named specs' and not specs:
        print('gate_plan: the named-specs step needs the specs: run <type> <id> <spec> ...', file=sys.stderr)
        return 2
    halted_at = _halted(root, work_tree_id(root))
    if halted_at:
        print(f'gate_plan: refused: the gate was stopped at {halted_at} and the work tree has not changed since. '
              f'Make the fix, then run the steps `python3 scripts/gate_plan.py plan {task_type}` lists in run '
              f'order; `python3 scripts/gate_plan.py stop --clear` continues without a change', file=sys.stderr)
        return NOT_RUN
    problem = run_order_problem(root, task_type, step_id, specs)
    if problem:
        print(f'gate_plan: refused: {problem}', file=sys.stderr)
        return NOT_RUN
    if entry['action'] != 'specs' and entry['kind'] != 'named specs':
        entry['specs'] = []
    execute = executor or _default_executor(root)
    if entry['command'] == LINT and (root / '.generated-manifest.json').exists():
        print('gate_plan: generated output present; running npm run cleanup before lint', flush=True)
        before = work_tree_id(root)
        code = execute('npm run cleanup')
        if code != 0:
            return code
        record_alias(root, before, work_tree_id(root))
    tree = work_tree_id(root)
    command = command_for(entry)
    _write_running(root, {'pid': os.getpid(), 'type': task_type, 'step': step_id, 'command': entry['command'],
                          'tree': tree, 'started': _now()})
    print(f'gate_plan: step {step_id}: {command}', flush=True)
    code = execute(command)
    if _read_json(halt_path(root)):
        print(f'gate_plan: step {step_id} stopped by `gate_plan.py stop` (exit {code}); nothing recorded',
              flush=True)
        return NOT_RUN
    after = work_tree_id(root)
    changed = _changed_inputs(root, entry['command'], tree, after)
    if changed:
        shown = ', '.join(changed[:5]) + (f' (+{len(changed) - 5})' if len(changed) > 5 else '')
        print(f'gate_plan: step {step_id} (exit {code}): files it reads changed while it ran ({shown}); '
              f'nothing recorded. Run the steps `python3 scripts/gate_plan.py plan {task_type}` lists, in run '
              f'order', flush=True)
        return NOT_RUN
    if code != 0:
        record_failure(root, entry['key'], tree)
        print(f'gate_plan: step {step_id} FAILED (exit {code}); recorded as failed on tree {tree[:12]}', flush=True)
        return code
    record_pass(root, entry['key'], tree)
    if entry['command'] == BUILD:
        record_alias(root, tree, after)
    print(f'gate_plan: step {step_id} passed; recorded on tree {tree[:12]}', flush=True)
    return 0


# --------------------------------------------------------------------------- CLI

def format_plan(task_type: str, entries: list[dict]) -> str:
    lines = [f'Gate plan: {task_type} (.claude/commands/{task_type}.md)',
             '| # | phase | step | action | needs | stops later phases | reason |',
             '|---|---|---|---|---|---|---|']
    for e in entries:
        command = command_for(e)
        lines.append(f'| {e["id"]} | {e["phase"]} | `{command}` | {e["action"]} | {e["needs"] or "-"} | '
                     f'{"yes" if e["stops_later"] else "no"} | {e["reason"]} |')
    todo = pending(entries)
    lines.append(f'{len(todo)} step(s) to run: ' + (', '.join(e['id'] for e in todo) if todo else 'none'))
    return '\n'.join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--root', default=None, help='repository root (default: this checkout)')
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_plan = sub.add_parser('plan')
    p_plan.add_argument('type')
    p_plan.add_argument('--specs', nargs='*', default=[])
    p_plan.add_argument('--json', action='store_true')
    p_run = sub.add_parser('run')
    p_run.add_argument('type')
    p_run.add_argument('step')
    p_run.add_argument('specs', nargs='*')
    p_stop = sub.add_parser('stop', help='end the running step and refuse runs until the work tree changes')
    p_stop.add_argument('--clear', action='store_true', help='allow runs again without a change')
    sub.add_parser('tree')
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path(git(Path.cwd(), 'rev-parse', '--show-toplevel').strip())
    if args.cmd == 'stop':
        return stop_run(root, clear=args.clear)
    if args.cmd == 'tree':
        print(work_tree_id(root))
        return 0
    if args.cmd == 'plan':
        entries = plan(root, args.type, args.specs)
        print(json.dumps(entries, indent=1) if args.json else format_plan(args.type, entries))
        return 0
    return run_step(root, args.type, args.step, args.specs)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
