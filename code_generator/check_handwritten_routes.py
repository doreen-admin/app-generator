#!/usr/bin/env python3
"""
check_handwritten_routes.py -- flag hand-written API routes that write without
a permission check or rate limiting.

`check_generated.py` covers the files the generator writes. A consumer app's
own routes under `app/api/**/route.ts` (custom integrations, bespoke
endpoints) go through neither the entity service layer nor any gate, so a
route can omit both guards unnoticed. This script scans those routes.

A route file is *hand-written* when it is not listed in the generation
manifest (`.generated-manifest.json`) as a regenerated file and does not
carry the `AUTO-GENERATED` marker. A write-once stub counts as hand-written:
the consumer owns it after the first run. A hand-written route *writes* when it exports a `POST`, `PUT`, `PATCH`
or `DELETE` handler, or calls a direct `prisma.<model>.<write>(` method. A
writing route is flagged when its source (comments stripped) lacks either:

1. a permission check -- a call to `requireApiPermission(`, `requireApiRecordPermission(`, `requireEntityPermission(`, `requireRecordPermission(`
   or `requireScheduledTaskRole(`. Authentication alone (`authenticate(`,
   `requireSession(`, ...) answers "who is calling", not "may they do this".
2. rate limiting -- a call to `getRateLimiter(`, the limiter in
   `lib/rate-limit`.

The check is a static, per-file text match, deliberately simple: it does not
follow imports, so a route that delegates both guards to a shared wrapper in
another file must either call the helper in the route itself or be listed in
the allowlist. A match means the call is present, not that it guards the right
operation; review still decides that.

A route that is correct without one of the guards (a public sign-up route, a
token-authenticated refresh, a route whose caller is the signed-in user acting
on their own rows) is listed in `check_handwritten_routes_allowlist.yaml`
(sibling of this script, or the file given with `--allowlist`). Each entry
names the route `path`, the `skip` list (`permission`, `rate-limit`) and a
required `reason`. An entry that no longer matches a flagged route is reported
as stale, so the list cannot drift from the tree.

Direct writes in hand-written code (Issue #1257)
-----------------------------------------------
The same run also scans every hand-written TypeScript file under `lib/`, `app/`
and `components/` (plus `auth.ts` and `proxy.ts`; test files excluded) for a
direct `prisma.<model>.<write>(` or `tx.<model>.<write>(` call. Hand-written
code writes entity rows through the permission-checked entry points in
`lib/<entity>/checked.ts`; a file that legitimately writes directly
(authentication tokens, sessions, notifications, the approval engine, ...) is
listed under `direct_writes:` in the allowlist with a `reason`. Generated files
are skipped as above; an entry for a file the manifest records as generated is
not reported as stale, so the list works with and without a generate-code run.

Consumer allowlist (Issue #1505)
-------------------------------
A consumer app records its own exemptions and direct writes in
`check_handwritten_routes_allowlist.consumer.yaml` next to this script (the
consumer keeps it as `prj/code_generator/check_handwritten_routes_allowlist.consumer.yaml`
and prj:sync copies it here), or in the file given with `--consumer-allowlist`.
It is read in addition to the generator's own list and has the same two
sections. Every entry there needs a `reason` and an `expires` date
(YYYY-MM-DD); an entry past its date exempts nothing and fails the check. Its
stale entries are reported like the generator's, marked `[consumer allowlist]`.

Usage:
    python check_handwritten_routes.py [<project-root>] [--allowlist <file>] [--consumer-allowlist <file>]

Exit codes:
    0 -- no violations
    1 -- at least one violation or stale allowlist entry
    2 -- invocation / configuration error
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

from manifest import MANIFEST_FILENAME

_GENERATED_MARKER = 'AUTO-GENERATED'
_ALLOWLIST_PATH = Path(__file__).parent / 'check_handwritten_routes_allowlist.yaml'
# A consumer app's own entries (Issue #1505): `prj/code_generator/<this name>`, which prj:sync copies next
# to this script. Not shipped by the generator; read in addition to _ALLOWLIST_PATH.
_CONSUMER_ALLOWLIST_PATH = Path(__file__).parent / 'check_handwritten_routes_allowlist.consumer.yaml'

_HTTP_WRITE_HANDLER = re.compile(
    r'\bexport\s+(?:async\s+)?(?:function\s+|const\s+)(POST|PUT|PATCH|DELETE)\b'
)
_DIRECT_WRITE = re.compile(
    r'\bprisma\.[A-Za-z_]\w*\.(create|update|delete|upsert|createMany|updateMany|deleteMany)\s*\('
)
_PERMISSION_CALL = re.compile(
    r'\b(requireApiPermission|requireApiRecordPermission|requireEntityPermission|requireRecordPermission|requireScheduledTaskRole)\s*\('
)
_RATE_LIMIT_CALL = re.compile(r'\bgetRateLimiter\s*\(')
# Issue #1257: a direct write anywhere in hand-written code, inside a transaction too.
_ANY_DIRECT_WRITE = re.compile(
    r'\b(?:prisma|tx)\.[A-Za-z_]\w*\.(create|update|delete|upsert|createMany|updateMany|deleteMany)\s*\('
)
_DIRECT_WRITE_GUARD = 'direct-write'
_EXPIRED_GUARD = 'expired'
_SOURCE_DIRS = ('lib', 'app', 'components')
_SOURCE_ROOT_FILES = ('auth.ts', 'proxy.ts')
_TEST_FILE = re.compile(r'\.test\.tsx?$|/__tests__/')

_GUARDS = {
    'permission': _PERMISSION_CALL,
    'rate-limit': _RATE_LIMIT_CALL,
}


@dataclass(frozen=True)
class Violation:
    path: str
    guard: str  # 'permission' | 'rate-limit' | 'direct-write' | 'expired'
    detail: str = ''

    def __str__(self) -> str:
        if self.guard == _EXPIRED_GUARD:
            return (f'{self.path}: allowlist entry expired on {self.detail}; fix the file '
                    'or renew the entry with a new `expires` date and reason')
        if self.guard == _DIRECT_WRITE_GUARD:
            return (f'{self.path}: writes through Prisma directly; write through lib/<entity>/checked.ts, '
                    'or list the file under direct_writes with a reason')
        return f'{self.path}: writes but has no {self.guard} check'


def _strip_comments(text: str) -> str:
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    return re.sub(r'(?m)^\s*//.*$|(?<=\s)//.*$', '', text)


def _manifest_paths(root: Path) -> tuple[set[str], set[str]]:
    """(overwritten, stub) route paths recorded by the last generate-code run.

    A write-once stub is generated once and then owned by the consumer, so it
    counts as hand-written.
    """
    manifest = root / MANIFEST_FILENAME
    if not manifest.is_file():
        return set(), set()
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return set(), set()
    overwritten: set[str] = set()
    stubs: set[str] = set()
    for entry in data.get('files', []):
        (stubs if entry.get('mode') == 'stub' else overwritten).add(entry.get('path', ''))
    return overwritten, stubs


def _route_files(root: Path) -> list[Path]:
    api = root / 'app' / 'api'
    return sorted(api.rglob('route.ts')) if api.is_dir() else []


def _source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for d in _SOURCE_DIRS:
        base = root / d
        if base.is_dir():
            files.extend(p for p in base.rglob('*') if p.suffix in ('.ts', '.tsx') and p.is_file())
    files.extend(root / f for f in _SOURCE_ROOT_FILES if (root / f).is_file())
    return sorted(
        p for p in files
        if not _TEST_FILE.search(p.relative_to(root).as_posix())
        and '/generated/' not in f'/{p.relative_to(root).as_posix()}'
        and 'node_modules' not in p.parts
    )


def _expires(entry: dict, required: bool) -> date | None:
    """The entry's `expires` date (YYYY-MM-DD); required in the consumer allowlist (Issue #1505)."""
    value = entry.get('expires')
    if value is None:
        if required:
            raise ValueError(f'consumer allowlist entry needs `expires` (YYYY-MM-DD): {entry!r}')
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f'allowlist entry `expires` must be a date (YYYY-MM-DD): {entry!r}') from None


def _read_yaml(path: Path | None) -> dict:
    if path is None or not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    if not isinstance(data, dict):
        raise ValueError(f'{path}: top level must be a mapping')
    return data


def _load_direct_write_allowlist(path: Path | None, consumer: bool = False) -> list[dict]:
    entries = _read_yaml(path).get('direct_writes') or []
    for e in entries:
        if not isinstance(e, dict) or not e.get('path') or not e.get('reason'):
            raise ValueError(f'direct_writes entry needs `path` and `reason`: {e!r}')
        e['_expires'] = _expires(e, consumer)
    return entries


def _load_allowlist(path: Path | None, consumer: bool = False) -> list[dict]:
    entries = _read_yaml(path).get('exemptions') or []
    for e in entries:
        if not isinstance(e, dict) or not e.get('path') or not e.get('reason'):
            raise ValueError(f'allowlist entry needs `path` and `reason`: {e!r}')
        bad = set(e.get('skip') or []) - set(_GUARDS)
        if not e.get('skip') or bad:
            raise ValueError(f'allowlist entry `skip` must list {sorted(_GUARDS)}: {e!r}')
        e['_expires'] = _expires(e, consumer)
    return entries


def check(
    root: Path,
    allowlist_path: Path = _ALLOWLIST_PATH,
    consumer_allowlist_path: Path | None = None,
    today: date | None = None,
) -> tuple[list[Violation], list[str]]:
    """Return (violations, stale allowlist paths).

    `consumer_allowlist_path` is read in addition to `allowlist_path` (Issue #1505). Its entries need an
    `expires` date; an entry past it exempts nothing and is reported. Its stale entries are marked
    `[consumer allowlist]`.
    """
    today = today or date.today()
    sources = [(allowlist_path, False), (consumer_allowlist_path, True)]
    violations: list[Violation] = []
    expired: list[Violation] = []

    def _live(entries: list[dict], consumer: bool) -> list[dict]:
        live = []
        for e in entries:
            if e['_expires'] is not None and e['_expires'] < today:
                expired.append(Violation(e['path'], _EXPIRED_GUARD, f"{e['_expires'].isoformat()}{_tag(consumer)}"))
            else:
                live.append(e)
        return live

    allowlists = [(_live(_load_allowlist(path, consumer), consumer), consumer) for path, consumer in sources]
    direct_lists = [(_live(_load_direct_write_allowlist(path, consumer), consumer), consumer) for path, consumer in sources]
    overwritten, stubs = _manifest_paths(root)
    flagged: list[Violation] = []
    for file in _route_files(root):
        rel = file.relative_to(root).as_posix()
        raw = file.read_text(encoding='utf-8')
        if rel in overwritten or (_GENERATED_MARKER in raw and rel not in stubs):
            continue
        code = _strip_comments(raw)
        if not (_HTTP_WRITE_HANDLER.search(code) or _DIRECT_WRITE.search(code)):
            continue
        for guard, pattern in _GUARDS.items():
            if not pattern.search(code):
                flagged.append(Violation(rel, guard))

    exempt = {(e['path'], g) for entries, _ in allowlists for e in entries for g in e['skip']}
    violations += [v for v in flagged if (v.path, v.guard) not in exempt]
    flagged_keys = {(v.path, v.guard) for v in flagged}
    stale: list[str] = []
    for entries, consumer in allowlists:
        keys = {(e['path'], g) for e in entries for g in e['skip']}
        stale += sorted(f'{p} ({g}){_tag(consumer)}' for p, g in keys if (p, g) not in flagged_keys)

    # Issue #1257: direct Prisma writes anywhere in hand-written code.
    direct_allowed = {e['path'] for entries, _ in direct_lists for e in entries}
    direct_flagged: set[str] = set()
    generated: set[str] = set()
    for file in _source_files(root):
        rel = file.relative_to(root).as_posix()
        raw = file.read_text(encoding='utf-8')
        if rel in overwritten or (_GENERATED_MARKER in raw and rel not in stubs):
            generated.add(rel)
            continue
        if _ANY_DIRECT_WRITE.search(_strip_comments(raw)):
            direct_flagged.add(rel)
    violations += [Violation(p, _DIRECT_WRITE_GUARD) for p in sorted(direct_flagged - direct_allowed)]
    for entries, consumer in direct_lists:
        paths = {e['path'] for e in entries}
        stale += sorted(f'{p} ({_DIRECT_WRITE_GUARD}){_tag(consumer)}' for p in paths - direct_flagged - generated)
    return violations + expired, stale


def _tag(consumer: bool) -> str:
    return ' [consumer allowlist]' if consumer else ''


def main(argv: list[str]) -> int:
    args = list(argv[1:])
    allowlist = _ALLOWLIST_PATH
    consumer_allowlist = _CONSUMER_ALLOWLIST_PATH
    for flag in ('--allowlist', '--consumer-allowlist'):
        if flag not in args:
            continue
        i = args.index(flag)
        if i + 1 >= len(args):
            print(f'{flag} needs a file', file=sys.stderr)
            return 2
        if flag == '--allowlist':
            allowlist = Path(args[i + 1])
        else:
            consumer_allowlist = Path(args[i + 1])
        del args[i:i + 2]
    if len(args) > 1:
        print(__doc__, file=sys.stderr)
        return 2
    root = Path(args[0] if args else '.').resolve()
    if not (root / 'app' / 'api').is_dir():
        print(f'no app/api directory under {root}', file=sys.stderr)
        return 2
    try:
        violations, stale = check(root, allowlist, consumer_allowlist)
    except (ValueError, yaml.YAMLError) as e:
        print(f'bad allowlist: {e}', file=sys.stderr)
        return 2
    for v in violations:
        print(v)
    for s in stale:
        print(f'stale allowlist entry (no longer flagged): {s}')
    if violations or stale:
        print(f'check_handwritten_routes: {len(violations)} violation(s), {len(stale)} stale entr(ies)')
        return 1
    print('check_handwritten_routes: OK')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
