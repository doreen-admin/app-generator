"""scripts/check_docs_only_change.sh, the scope check of the update-docs task type.

Its two pathspec lists must equal the `:(exclude...)` lines of the `detect-changes` job in
.github/workflows/ci.yml (generator profile) and docs/consumer-commands/ci.yml (consumer profile), so the
local gate can never call a change docs-only that CI runs the full suite for. See
docs/knowledge/update-docs-gate.md.
"""
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'check_docs_only_change.sh'
PATHSPEC = re.compile(r"'(:\(exclude[^)]*\)[^']+)'")


def _script_block(profile: str) -> list[str]:
    text = SCRIPT.read_text(encoding='utf-8')
    block = re.search(rf'# BEGIN {profile} pathspecs.*?\n(.*?)# END {profile} pathspecs', text, re.S)
    assert block, f'{profile} pathspec block not found in {SCRIPT.name}'
    return PATHSPEC.findall(block.group(1))


def _ci_pathspecs(ci_file: Path) -> list[str]:
    text = ci_file.read_text(encoding='utf-8')
    job = text[text.index('  detect-changes:'):]
    # Only the shell of the `run:` step: the comments above it quote pathspecs too.
    job = job[job.index('run: |'):job.index('docs_only=true')]
    return PATHSPEC.findall(job)


@pytest.mark.parametrize('profile, ci_file', [
    ('generator', REPO / '.github' / 'workflows' / 'ci.yml'),
    ('consumer', REPO / 'docs' / 'consumer-commands' / 'ci.yml'),
])
def test_pathspecs_match_ci(profile, ci_file):
    from_ci = _ci_pathspecs(ci_file)
    assert from_ci, f'no :(exclude) pathspec found in {ci_file}'
    assert _script_block(profile) == from_ci


def test_generator_ci_still_treats_consumer_commands_as_code():
    assert "git diff --name-only \"$BASE\" HEAD -- docs/consumer-commands" in (
        REPO / '.github' / 'workflows' / 'ci.yml').read_text(encoding='utf-8')
    assert "GENERATOR_NEVER_DOCS=('docs/consumer-commands')" in SCRIPT.read_text(encoding='utf-8')


# --------------------------------------------------------------------------- behaviour

def _git(repo: Path, *args: str) -> None:
    subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, 'init', '-q', '-b', 'develop')
    _git(tmp_path, 'config', 'user.email', 'test@example.com')
    _git(tmp_path, 'config', 'user.name', 'test')
    (tmp_path / 'docs' / 'knowledge').mkdir(parents=True)
    (tmp_path / 'docs' / 'knowledge' / 'a.md').write_text('a\n')
    (tmp_path / 'app.ts').write_text('export const a = 1;\n')
    _git(tmp_path, 'add', '.')
    _git(tmp_path, 'commit', '-q', '-m', 'init')
    _git(tmp_path, 'checkout', '-q', '-b', 'feature')
    return tmp_path


def _check(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(['bash', str(SCRIPT), *args, 'develop'], cwd=repo, capture_output=True, text=True)


def _write(repo: Path, rel: str, text: str = 'x\n') -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)


def test_docs_change_passes(repo):
    _write(repo, 'docs/knowledge/a.md', 'b\n')
    _write(repo, 'README.md')
    _write(repo, 'CHANGELOG.md')
    assert _check(repo).returncode == 0


def test_committed_code_change_fails(repo):
    _write(repo, 'app.ts', 'export const a = 2;\n')
    _git(repo, 'commit', '-q', '-am', 'code')
    result = _check(repo)
    assert result.returncode == 1
    assert 'app.ts' in result.stderr


def test_untracked_code_file_fails(repo):
    _write(repo, 'lib/new.ts')
    result = _check(repo)
    assert result.returncode == 1
    assert 'lib/new.ts' in result.stderr


def test_consumer_commands_is_not_docs_for_the_generator(repo):
    _write(repo, 'docs/consumer-commands/update-code.md')
    assert _check(repo).returncode == 1
    assert _check(repo, '--profile', 'consumer').returncode == 0


@pytest.mark.parametrize('rel', ['AGENTS.md', '.claude/commands/update-code.md', '.codex/prompts/update-code.md'])
def test_agent_files_are_not_docs_for_the_generator(repo, rel):
    _write(repo, rel)
    assert _check(repo).returncode == 1


def test_consumer_profile_follows_the_consumer_ci_list(repo):
    _write(repo, 'AGENTS.md')
    _write(repo, 'NOTES.md')
    _write(repo, 'spec/feature.md')
    _write(repo, 'scripts/check_something.sh')
    assert _check(repo, '--profile', 'consumer').returncode == 0
    _write(repo, '.claude/commands/update-code.md')
    assert _check(repo, '--profile', 'consumer').returncode == 1


def test_missing_base_fails_closed(repo):
    result = subprocess.run(['bash', str(SCRIPT), 'no-such-ref'], cwd=repo, capture_output=True, text=True)
    assert result.returncode == 1
    assert 'not found' in result.stderr


def test_unknown_profile_fails(repo):
    assert _check(repo, '--profile', 'other').returncode == 1
