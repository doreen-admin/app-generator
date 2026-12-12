"""Tests for code_generator/check_handwritten_routes.py."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from check_handwritten_routes import _ALLOWLIST_PATH, check, main

_GUARDED = """
import { requireApiPermission } from '@/lib/api-auth';
import { getRateLimiter } from '@/lib/rate-limit';
export async function POST(request) {
  await requireApiPermission(userId, 'widget', 'create');
  await getRateLimiter().check('api:write', userId);
}
"""


def _route(root: Path, rel: str, body: str) -> None:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body)


def _flags(root: Path, allowlist: Path | None = None):
    # The route guards only; the direct-write rule (Issue #1257) is covered by _direct below.
    violations, stale = check(root, allowlist or root / 'none.yaml')
    return (sorted((v.path, v.guard) for v in violations if v.guard != 'direct-write'),
            [s for s in stale if 'direct-write' not in s])


def test_guarded_write_route_passes(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts', _GUARDED)
    assert _flags(tmp_path) == ([], [])


def test_write_without_guards_is_flagged_for_each(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts',
           "export async function POST() { return Response.json({}); }")
    assert _flags(tmp_path)[0] == [
        ('app/api/custom/route.ts', 'permission'),
        ('app/api/custom/route.ts', 'rate-limit'),
    ]


def test_authentication_alone_is_not_a_permission_check(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts',
           "import { getRateLimiter } from '@/lib/rate-limit';\n"
           "export async function PUT(r) { await requireCaller(r); await getRateLimiter().check('a', 'b'); }")
    assert _flags(tmp_path)[0] == [('app/api/custom/route.ts', 'permission')]


def test_read_only_route_is_ignored(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts',
           "export async function GET() { return prisma.widget.findMany(); }")
    assert _flags(tmp_path) == ([], [])


def test_direct_prisma_write_in_a_get_handler_is_a_write(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts',
           "export async function GET() { await prisma.widget.deleteMany({}); }")
    assert len(_flags(tmp_path)[0]) == 2


def test_guard_names_in_comments_do_not_count(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts',
           "// requireApiPermission( getRateLimiter(\n"
           "/* requireEntityPermission( */\n"
           "export async function POST() {}")
    assert len(_flags(tmp_path)[0]) == 2


def test_const_handler_form_is_detected(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts', "export const DELETE = async () => null;")
    assert len(_flags(tmp_path)[0]) == 2


def test_generated_routes_are_skipped_by_marker_and_by_manifest(tmp_path):
    bare = "export async function POST() {}"
    _route(tmp_path, 'app/api/marked/route.ts', "// AUTO-GENERATED - DO NOT EDIT\n" + bare)
    _route(tmp_path, 'app/api/listed/route.ts', bare)
    (tmp_path / '.generated-manifest.json').write_text(json.dumps({
        'files': [{'path': 'app/api/listed/route.ts', 'mode': 'overwrite'}]}))
    assert _flags(tmp_path) == ([], [])


def test_write_once_stub_counts_as_hand_written(tmp_path):
    _route(tmp_path, 'app/api/stub/route.ts',
           "// AUTO-GENERATED stub\nexport async function POST() {}")
    (tmp_path / '.generated-manifest.json').write_text(json.dumps({
        'files': [{'path': 'app/api/stub/route.ts', 'mode': 'stub'}]}))
    assert len(_flags(tmp_path)[0]) == 2


def test_allowlist_exempts_only_listed_guards_and_reports_stale(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts', "export async function POST() {}")
    allow = tmp_path / 'allow.yaml'
    allow.write_text(
        "exemptions:\n"
        "  - {path: app/api/custom/route.ts, skip: [permission], reason: test}\n"
        "  - {path: app/api/gone/route.ts, skip: [permission], reason: test}\n")
    violations, stale = _flags(tmp_path, allow)
    assert violations == [('app/api/custom/route.ts', 'rate-limit')]
    assert stale == ['app/api/gone/route.ts (permission)']


@pytest.mark.parametrize('entry', [
    "{path: a, skip: [permission]}",             # no reason
    "{path: a, skip: [bogus], reason: x}",       # unknown guard
    "{path: a, reason: x}",                      # no skip
])
def test_malformed_allowlist_entry_is_rejected(tmp_path, entry):
    allow = tmp_path / 'allow.yaml'
    allow.write_text(f"exemptions:\n  - {entry}\n")
    with pytest.raises(ValueError):
        check(tmp_path, allow)


def test_main_exit_codes(tmp_path, capsys):
    assert main(['x', str(tmp_path)]) == 2  # no app/api
    _route(tmp_path, 'app/api/custom/route.ts', "export async function POST() {}")
    assert main(['x', str(tmp_path), '--allowlist', str(tmp_path / 'n.yaml')]) == 1
    _route(tmp_path, 'app/api/custom/route.ts', _GUARDED)
    assert main(['x', str(tmp_path), '--allowlist', str(tmp_path / 'n.yaml')]) == 0


def test_repository_routes_pass_with_shipped_allowlist():
    repo = Path(__file__).resolve().parents[2]
    violations, stale = check(repo, _ALLOWLIST_PATH)
    assert not violations, [str(v) for v in violations]
    assert not stale, stale


# --- direct writes in hand-written code (Issue #1257) ---------------------------------------------

def _direct(root: Path, allowlist: Path | None = None):
    violations, stale = check(root, allowlist or root / 'none.yaml')
    return sorted(v.path for v in violations if v.guard == 'direct-write'), [s for s in stale if 'direct-write' in s]


def test_direct_write_in_hand_written_lib_code_is_flagged(tmp_path):
    _route(tmp_path, 'lib/custom/sync.ts', "export async function sync() { await prisma.widget.update({ where: { id }, data }); }")
    _route(tmp_path, 'lib/custom/tx.ts', "await prisma.$transaction(async (tx) => { await tx.widget.deleteMany({}); });")
    _route(tmp_path, 'app/[locale]/custom/actions.ts', "'use server';\nexport async function a() { await prisma.widget.create({ data }); }")
    assert _direct(tmp_path)[0] == ['app/[locale]/custom/actions.ts', 'lib/custom/sync.ts', 'lib/custom/tx.ts']


def test_reads_comments_tests_and_checked_writes_are_not_flagged(tmp_path):
    _route(tmp_path, 'lib/custom/read.ts', "export const f = () => prisma.widget.findMany();")
    _route(tmp_path, 'lib/custom/comment.ts', "// prisma.widget.update( is how it used to work\nexport {};")
    _route(tmp_path, 'lib/custom/sync.test.ts', "await prisma.widget.create({ data });")
    _route(tmp_path, 'lib/custom/checked.ts', "await checkedUpdateWidget(actorId, id, name);")
    _route(tmp_path, 'app/generated/prisma/client.ts', "prisma.widget.create(")
    assert _direct(tmp_path) == ([], [])


def test_generated_files_are_skipped(tmp_path):
    _route(tmp_path, 'lib/widget/service.ts', "await prisma.widget.create({ data });")
    _route(tmp_path, 'lib/widget/marked.ts', "// AUTO-GENERATED\nawait prisma.widget.create({ data });")
    (tmp_path / '.generated-manifest.json').write_text(json.dumps(
        {'files': [{'path': 'lib/widget/service.ts', 'mode': 'overwrite'}]}))
    assert _direct(tmp_path) == ([], [])


def test_direct_write_allowlist_needs_a_reason_and_reports_stale_entries(tmp_path):
    _route(tmp_path, 'lib/custom/sync.ts', "await prisma.widget.update({ where: { id }, data });")
    allow = tmp_path / 'allow.yaml'
    allow.write_text("direct_writes:\n  - path: lib/custom/sync.ts\n    reason: own rows only\n"
                     "  - path: lib/custom/gone.ts\n    reason: removed\n")
    assert _direct(tmp_path, allow) == ([], ['lib/custom/gone.ts (direct-write)'])
    allow.write_text("direct_writes:\n  - path: lib/custom/sync.ts\n")
    with pytest.raises(ValueError):
        check(tmp_path, allow)


def test_entry_for_a_generated_file_is_not_stale(tmp_path):
    _route(tmp_path, 'lib/compliance/anonymize_user.ts', "await tx.user.update({ where: { id }, data });")
    allow = tmp_path / 'allow.yaml'
    allow.write_text("direct_writes:\n  - path: lib/compliance/anonymize_user.ts\n    reason: generated\n")
    assert _direct(tmp_path, allow) == ([], [])
    (tmp_path / '.generated-manifest.json').write_text(json.dumps(
        {'files': [{'path': 'lib/compliance/anonymize_user.ts', 'mode': 'overwrite'}]}))
    assert _direct(tmp_path, allow) == ([], [])


def test_every_tracked_direct_write_in_this_repository_is_listed():
    import subprocess
    # Resolved from this file, not _ALLOWLIST_PATH: that one is relative when the module is imported through a
    # relative sys.path entry, and another test may have changed the working directory.
    root = Path(__file__).resolve().parents[2]
    tracked = set(subprocess.run(['git', 'ls-files'], cwd=root, capture_output=True, text=True, check=True).stdout.split())
    violations, stale = check(root, root / 'code_generator' / 'check_handwritten_routes_allowlist.yaml')
    assert not [v for v in violations if v.guard == 'direct-write' and v.path in tracked]
    assert not [s for s in stale if 'direct-write' in s]


# ---------------------------------------------------------------------------
# Issue #1505: a consumer app's own allowlist, read next to the generator's.
# ---------------------------------------------------------------------------

from datetime import date  # noqa: E402

_DRILL_HOOK = "export async function afterCreate(tx) { await tx.user_stage_progress.create({ data: {} }); }\n"


def _consumer(tmp_path: Path, body: str) -> Path:
    f = tmp_path / 'consumer.yaml'
    f.write_text(body)
    return f


def _consumer_check(tmp_path: Path, consumer: Path, today: date = date(2026, 12, 1)):
    return check(tmp_path, tmp_path / 'none.yaml', consumer, today=today)


def test_consumer_direct_write_with_reason_passes(tmp_path):
    _route(tmp_path, 'lib/puzzle/progress.ts', _DRILL_HOOK)
    consumer = _consumer(tmp_path, (
        "direct_writes:\n"
        "  - path: lib/puzzle/progress.ts\n"
        "    reason: Records the clear inside the drill save transaction.\n"
        "    expires: 2027-06-30\n"))
    assert _consumer_check(tmp_path, consumer) == ([], [])


def test_consumer_entries_add_to_the_generator_list(tmp_path):
    _route(tmp_path, 'lib/puzzle/progress.ts', _DRILL_HOOK)
    _route(tmp_path, 'lib/auth/token.ts', "export const f = () => prisma.session.create({ data: {} });\n")
    generator = tmp_path / 'allow.yaml'
    generator.write_text("direct_writes:\n  - {path: lib/auth/token.ts, reason: sessions}\n")
    consumer = _consumer(tmp_path, "direct_writes:\n  - {path: lib/puzzle/progress.ts, reason: r, expires: 2027-01-01}\n")
    assert check(tmp_path, generator, consumer, today=date(2026, 12, 1)) == ([], [])


@pytest.mark.parametrize('entry', [
    "{path: lib/puzzle/progress.ts, expires: 2027-01-01}",           # no reason
    "{path: lib/puzzle/progress.ts, reason: r}",                     # no expiry
    "{path: lib/puzzle/progress.ts, reason: r, expires: someday}",   # not a date
])
def test_consumer_entry_without_reason_or_expiry_fails(tmp_path, entry, capsys):
    _route(tmp_path, 'lib/puzzle/progress.ts', _DRILL_HOOK)
    consumer = _consumer(tmp_path, f"direct_writes:\n  - {entry}\n")
    with pytest.raises(ValueError):
        _consumer_check(tmp_path, consumer)
    _route(tmp_path, 'app/api/x/route.ts', "export async function GET() {}")
    assert main(['x', str(tmp_path), '--allowlist', str(tmp_path / 'none.yaml'),
                 '--consumer-allowlist', str(consumer)]) == 2


def test_stale_consumer_entry_is_reported(tmp_path):
    _route(tmp_path, 'app/api/custom/route.ts', "export async function POST() {}")
    consumer = _consumer(tmp_path, (
        "exemptions:\n"
        "  - {path: app/api/custom/route.ts, skip: [permission, rate-limit], reason: r, expires: 2027-01-01}\n"
        "  - {path: app/api/gone/route.ts, skip: [permission], reason: r, expires: 2027-01-01}\n"
        "direct_writes:\n"
        "  - {path: lib/gone.ts, reason: r, expires: 2027-01-01}\n"))
    violations, stale = _consumer_check(tmp_path, consumer)
    assert violations == []
    assert stale == [
        'app/api/gone/route.ts (permission) [consumer allowlist]',
        'lib/gone.ts (direct-write) [consumer allowlist]',
    ]


def test_expired_consumer_entry_exempts_nothing_and_fails(tmp_path):
    _route(tmp_path, 'lib/puzzle/progress.ts', _DRILL_HOOK)
    consumer = _consumer(tmp_path, "direct_writes:\n  - {path: lib/puzzle/progress.ts, reason: r, expires: 2026-11-30}\n")
    violations, stale = _consumer_check(tmp_path, consumer)
    assert sorted((v.path, v.guard) for v in violations) == [
        ('lib/puzzle/progress.ts', 'direct-write'),
        ('lib/puzzle/progress.ts', 'expired'),
    ]
    assert 'expired on 2026-11-30' in str(next(v for v in violations if v.guard == 'expired'))
    assert stale == []


def test_main_reads_the_consumer_allowlist(tmp_path, capsys):
    _route(tmp_path, 'app/api/x/route.ts', "export async function GET() {}")
    _route(tmp_path, 'lib/puzzle/progress.ts', _DRILL_HOOK)
    none = str(tmp_path / 'none.yaml')
    assert main(['x', str(tmp_path), '--allowlist', none, '--consumer-allowlist', none]) == 1
    consumer = _consumer(tmp_path, "direct_writes:\n  - {path: lib/puzzle/progress.ts, reason: r, expires: 2999-01-01}\n")
    assert main(['x', str(tmp_path), '--allowlist', none, '--consumer-allowlist', str(consumer)]) == 0
