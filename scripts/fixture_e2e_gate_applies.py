#!/usr/bin/env python3
"""Says whether a fixture E2E gate step of the update-generator gate applies to a change.

    python3 scripts/fixture_e2e_gate_applies.py <npm-script> [--base <ref>]
    python3 scripts/fixture_e2e_gate_applies.py --list

<npm-script> is the gate's npm script, e.g. `test:child-datagrid-e2e-gate`. Prints `yes` when the change
(the diff from the merge base of <ref> and HEAD to the work tree, plus untracked files that are not ignored)
touches a path of that gate's list below, `no` otherwise. Default base: origin/develop, as
scripts/mobile_pw_gate_applies.sh.

Fails closed: an unknown gate, a base that cannot be resolved or a git error prints `yes`.

The lists are deliberately narrow: the gate's own fixture, check script and shared machinery, plus the
generator modules, templates and hand-written files of the feature the fixture exists for. A change to the
shared generator core (build_context.py, generators.py, form_upsert.tsx.jinja2, service.ts.jinja2, ...) does
not trigger a fixture gate locally; steps 17 and 18 (the repository's own app) cover it locally, and CI runs
every fixture gate on every non-docs push. See .claude/commands/update-generator.md ("Steps 14a-14h") and
docs/knowledge/gate-reverification.md.

Standard library only: scripts/gate_plan.py imports it, and so does the Stop hook through gate_plan.
"""
from __future__ import annotations

import argparse
import fnmatch
import subprocess
import sys
from pathlib import Path

DEFAULT_BASE = 'origin/develop'

# Pattern forms: `dir/` is a directory prefix, a pattern with `*` is an fnmatch glob (`*` crosses `/`),
# anything else is one file.

# What every fixture E2E gate runs through.
COMMON: list[str] = [
    'scripts/compose_child_datagrid_e2e_fixture.py',  # merges a fixture into the disposable copy
    'scripts/gate_run_lock.sh',                       # single-run lock of the e2e gate scripts
    'scripts/run-e2e.js',                             # starts the copy's server and runs Cypress
    'cypress.config.ts',
]

ATTACHMENT = [
    'code_generator/templates/api_attachments_route.ts.jinja2',
    'code_generator/templates/attachment_*.jinja2',
    'lib/attachment/',
]

GATES: dict[str, list[str]] = {
    # 14a: embedded child DataGrid written from the parent screens, FK labels, x-create-inline.
    'test:child-datagrid-e2e-gate': [
        'code_generator/tests/fixtures/child_datagrid_e2e_gate/',
        'scripts/check_child_datagrid_e2e_gate_fixture.sh',
        'cypress/support/datagrid-helpers.ts',
        'code_generator/templates/column_def.tsx.jinja2',
        'code_generator/templates/exclusive_parents.ts.jinja2',
        'code_generator/templates/inline_create_*.jinja2',
        'components/_standard/DataGridClient.tsx',
        'components/_standard/DataGridDatePickers.tsx',
        'components/_standard/DateTimeWrapper.tsx',      # required date stand-in (Issue #1487)
        'components/_standard/FieldsDataGrid.tsx',
        'components/_standard/OrderedFieldsDataGrid.tsx',
        'components/_standard/InlineCreate.tsx',
        'lib/_datagrid_date.ts',
        # x-autocomplete-context pickers, the generated spec's relation picking and the test-helper
        # hooks (ac_run, hook_slot; Issues #1493-#1495).
        'cypress/support/commands.ts',
        'cypress/support/dependency-values.ts',
        'code_generator/templates/test_helper.ts.jinja2',
        'code_generator/templates/helper_custom_stub.ts.jinja2',
        'code_generator/templates/autocomplete_filter_stub.ts.jinja2',
        'components/_standard/EntityAutocomplete.tsx',
    ],
    # 14b: a child embedded with x-outputType: list, association add / remove from the parent screen.
    'test:list-child-e2e-gate': [
        'code_generator/tests/fixtures/list_child_e2e_gate/',
        'scripts/check_list_child_e2e_gate_fixture.sh',
        'code_generator/templates/column_def.tsx.jinja2',
        'code_generator/templates/form_view.tsx.jinja2',
        'components/_standard/DataGridClient.tsx',
    ],
    # 14c: comment REST routes, @-mention user search, attachments route of an attachable owner.
    'test:comment-rest-e2e-gate': [
        'code_generator/tests/fixtures/comment_rest_e2e_gate/',
        'scripts/check_comment_rest_e2e_gate_fixture.sh',
        'code_generator/templates/comment_*.jinja2',
        'code_generator/templates/api_comment*.jinja2',
        'code_generator/templates/mention_*.jinja2',
        'code_generator/templates/reaction_*.jinja2',
        *ATTACHMENT,
        'components/_standard/Comment*.tsx',
        'components/_standard/Mention*.tsx',
        'components/_standard/AttachmentSection.tsx',
    ],
    # 14d: scheduled-task admin REST routes.
    'test:scheduled-task-e2e-gate': [
        'code_generator/tests/fixtures/scheduled_task_e2e_gate/',
        'scripts/check_scheduled_task_e2e_gate_fixture.sh',
        'code_generator/templates/scheduled_task_*.jinja2',
        'code_generator/templates/service_scheduled*.jinja2',
    ],
    # 14e: x-version-of identity and version entity.
    'test:version-of-e2e-gate': [
        'code_generator/tests/fixtures/version_of_e2e_gate/',
        'scripts/check_version_of_e2e_gate_fixture.sh',
        'code_generator/version_of.py',
        'code_generator/templates/version_*.jinja2',
        'code_generator/templates/submit_for_approval.ts.jinja2',
        'code_generator/templates/virtual_resolver.ts.jinja2',
        'components/_standard/VersionHistoryPanel.tsx',
        'lib/_version_diff.ts',
    ],
    # 14f: generated security tests against organization-scoped entities with FKs and opt-in features.
    'test:security-matrix-e2e-gate': [
        'code_generator/tests/fixtures/security_matrix_e2e_gate/',
        'scripts/check_security_matrix_e2e_gate_fixture.sh',
        'code_generator/security_matrix.py',
        'code_generator/security_matrix*.yaml',
        'code_generator/generators_test.py',
        'code_generator/templates/test_api_spec.cy.ts.jinja2',
        'code_generator/templates/test_helper.ts.jinja2',
        'code_generator/templates/checked_service.ts.jinja2',
        'cypress/support/security_helpers.ts',
        'cypress/support/security_seed.ts',
        # x-bridge: its only gate-run schema is this fixture (sx_memo), and the split route's fresh bridge rows.
        'code_generator/helpers/bridge_direction.py',
        'code_generator/templates/split_action_route.ts.jinja2',
    ],
    # 14g: secret markers must not leak through any GET route, export, header, log or bundle.
    'test:leak-canary-gate': [
        'code_generator/tests/fixtures/leak_canary_gate/',
        'scripts/check_leak_canary_gate_fixture.sh',
        'scripts/check_comment_rest_e2e_gate_fixture.sh',  # it reuses that script's machinery
        'scripts/run-next-start.js',
        'code_generator/leak_canary.py',
        'code_generator/leak_canary.yaml',
        'code_generator/templates/api_export_route.ts.jinja2',
        *ATTACHMENT,
        'lib/compliance/attachment_name_crypto.ts',
    ],
    # 14h: dashboard widget filter conditions, aggregate route, widget editor, dotted labelField labels,
    # and list labelFields filtered / sorted in the list and drawn as dashboard labels (Issue #1464).
    'test:dashboard-e2e-gate': [
        'code_generator/tests/fixtures/dashboard_e2e_gate/',
        'lib/_label_parts.ts',
        'scripts/check_dashboard_e2e_gate_fixture.sh',
        'cypress/support/dashboard-*.ts',
        'code_generator/templates/dashboard_*.jinja2',
        'components/dashboard/',
        'components/_standard/Dashboard*.tsx',
        'lib/dashboard/',
    ],
}


def matches(path: str, pattern: str) -> bool:
    if pattern.endswith('/'):
        return path.startswith(pattern)
    if '*' in pattern:
        return fnmatch.fnmatchcase(path, pattern)
    return path == pattern


def paths_of(gate: str) -> list[str] | None:
    """The trigger patterns of a gate, None when the gate is unknown."""
    own = GATES.get(gate)
    return None if own is None else COMMON + own


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return result.stdout


def changed_paths(root: Path, base: str = DEFAULT_BASE) -> list[str] | None:
    """Paths changed since the merge base of `base` and HEAD (work tree, untracked included); None on error."""
    try:
        merge_base = _git(root, 'merge-base', base, 'HEAD').strip()
        tracked = _git(root, 'diff', '--name-only', '--no-renames', '-z', merge_base)
        untracked = _git(root, 'ls-files', '--others', '--exclude-standard', '-z')
    except (RuntimeError, OSError):
        return None
    return sorted({p for p in (tracked + untracked).split('\0') if p})


def applies(root: Path, gate: str, base: str = DEFAULT_BASE, changed: list[str] | None = None) -> tuple[bool, str]:
    """(applies, reason). `changed` overrides the git diff (tests, or a caller that already has it)."""
    patterns = paths_of(gate)
    if patterns is None:
        return True, f'{gate} has no path list (fail closed)'
    if changed is None:
        changed = changed_paths(root, base)
        if changed is None:
            return True, f'cannot diff against {base} (fail closed)'
    hits = [p for p in changed if any(matches(p, pat) for pat in patterns)]
    if hits:
        shown = ', '.join(hits[:3]) + (f' (+{len(hits) - 3})' if len(hits) > 3 else '')
        return True, f'touches {shown}'
    return False, f'no path of {gate} changed since {base}'


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('gate', nargs='?', help='npm script of the gate, e.g. test:child-datagrid-e2e-gate')
    parser.add_argument('--base', default=DEFAULT_BASE)
    parser.add_argument('--list', action='store_true', help='print every gate with its trigger paths')
    parser.add_argument('-v', '--verbose', action='store_true', help='print the reason on stderr')
    args = parser.parse_args(argv)
    if args.list:
        for gate in GATES:
            print(gate)
            for pattern in paths_of(gate) or []:
                print(f'  {pattern}')
        return 0
    if not args.gate:
        parser.error('give a gate or --list')
    root = Path(_git(Path.cwd(), 'rev-parse', '--show-toplevel').strip())
    ok, reason = applies(root, args.gate.removeprefix('npm run '), args.base)
    if args.verbose:
        print(reason, file=sys.stderr)
    print('yes' if ok else 'no')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
