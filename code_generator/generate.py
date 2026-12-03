#!/usr/bin/env python3
"""
generate.py — Full Python code generator (replaces generate.ts + templates.ts).

Usage:
    cd code_generator/py
    python generate.py ../../json_schema_db_table.yaml ../../

This is a drop-in replacement for:
    npx tsx code_generator/generate.ts <schema.yaml> .

"""
import json
import re
import sys
import os
from pathlib import Path
from dataclasses import asdict

import yaml
from jinja2 import Environment, FileSystemLoader

from helpers.naming import to_pascal_case, to_camel_case
from helpers.bridge_direction import get_new_form_bridge
from helpers.bridge_prisma import emit_bridge_model, emit_parent_bridge_fk, emit_child_bridge_fk
from helpers.schema_helpers import get_flatten_rels
from generate_types import extract_entities, extract_named_constants
from mobile_e2e import FLOW_DIR as MOBILE_E2E_FLOW_DIR, build_flows as build_mobile_e2e_flows
from mobile_nav import build_mobile_nav
from nav_config import schema_declares_scheduled_tasks
from mobile_entities import (
    attachable_bridge_ready, build_mobile_entity_spec, ineligible_log_lines, ineligible_note, mobile_ineligible_reason,
)
from helpers.naming import to_title_case
from context import build_entity_context
from build_context import (
    build_context, build_anonymize_user_context, _get_actual_type, set_prisma_models,
    select_filter_sort_representatives, _exclusive_parent_all_columns,
)
from helpers.label_field import build_label_expression
from helpers.schema_helpers import derive_text_fields as _derive_text_fields
from helpers.schema_helpers import resolve_trigram_search_fields as _resolve_trigram_search_fields
from helpers.schema_helpers import trigram_filter_true_fields as _trigram_filter_true_fields
from helpers.schema_helpers import get_splittable_bridge_field
from helpers.schema_helpers import resolve_ledger_domain
from helpers.timezones import TIMEZONES, DEFAULT_MEMBER
from helpers.schema_helpers import get_entity_properties
from helpers.schema_helpers import get_self_only_flags
from helpers.schema_helpers import fk_reference_shapes, get_parent_relationships
from helpers.schema_helpers import resolve_set_fields as _resolve_set_fields
from helpers.schema_helpers import schema_has_direct_attachment_fk
from helpers.schema_helpers import get_parent_fk_props
from helpers.schema_helpers import is_optional_fk_to_parent
from helpers.schema_helpers import get_approval_lines_props
from helpers.schema_helpers import child_has_own_write_capability
from keys import x_approval as approval_key
from version_of import version_of_entities, version_of_for, version_of_children, version_of_prefill_plan, version_diff_children
from generators import (
    chart_context,
    page_list_context,
    actions_context,
    can_save_and_continue,
    service_context,
    column_def_context,
    form_view_context,
    form_upsert_context,
    build_dashboard_catalog,
    dashboard_filter_spec,
    build_attachable_owners,
    attachment_type_ts,
    attachment_type_values,
    reaction_type_ts,
    _build_approval_create_block_for_entity,
    _build_split_approval_inherit_block,
    _seed_entity_grant_flags,
    _raw_def,
    resolve_approval_submit_on,
    seed_entities_context,
    approval_lockdown_context,
    capabilities_context,
)
from generators_i18n import (
    update_i18n_and_config,
    _collect_field_keys,
    _collect_native_enum_namespaces,
    _collect_custom_component_sections,
    _merge_file_wins_messages,
)
from payment_config import payment_context
from validate import (
    validate_schema, validate_prisma_indexes,
    validate_self_only_creator_id_columns, validate_defaults_cross_schema,
    validate_submit_on_default_matches_prisma, validate_version_of_prisma,
    validate_attachment_provenance_columns,
    validate_direct_attachment_prerequisite,
    validate_direct_attachment_reverse_fields,
    validate_write_once_stub_asymmetry,
    validate_generator_config, mobile_generation_enabled, audit_log_storage_enabled, mobile_settings,
    SchemaValidationError,
)
import mobile_release
from generators_doc import build_doc_entity_context, build_doc_index_context, convert_md_to_mdx
from generators_openapi import build_entity_openapi, assemble_openapi_document
from generators_test import (
    helper_context,
    spec_context,
    tasks_registry_context,
    api_spec_context,
    db_helpers_context,
    reservation_helper_context,
    reservation_spec_context,
    set_entity_labels,
    set_messages_fields,
    set_messages_namespaces,
    set_prisma_uniques,
)
from schema_deriver import collect_unique_columns, parse_prisma_schema
from validation_context import build_validation_context
from manifest import ManifestRecorder, sha256_file, sha256_text
import security_matrix


# ---------------------------------------------------------------------------
# Jinja2 environment
# ---------------------------------------------------------------------------

def _make_env() -> Environment:
    here = Path(__file__).parent
    env = Environment(
        loader=FileSystemLoader(here / 'templates'),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters['pascal_case'] = to_pascal_case
    env.filters['camel_case'] = to_camel_case
    env.filters['tojson'] = json.dumps
    return env


# ---------------------------------------------------------------------------
# Bridge Prisma schema emission
# ---------------------------------------------------------------------------

def _collect_bridges(schema: dict) -> dict[str, dict]:
    """Collect all new-form x-bridge object declarations from the schema."""
    defs = schema.get('definitions', {})
    bridges: dict[str, dict] = {}
    for entity_name, entity_def in defs.items():
        if not entity_name.startswith('__') or not isinstance(entity_def, dict):
            continue
        bridge = get_new_form_bridge(entity_def)
        if bridge:
            bridges[bridge['name']] = bridge
    return bridges


def build_bridge_prisma_additions(schema: dict) -> str:
    """Generate Prisma model additions for all new-form FK-on-parent bridge models.

    Returns a Prisma-compatible string block with bridge model blocks and FK comment
    lines documenting required parent/child additions. Used as reference documentation
    (bridge_additions.prisma). The actual injection into schema.prisma is done by
    inject_bridge_into_schema().
    """
    bridges = _collect_bridges(schema)
    if not bridges:
        return ''

    blocks: list[str] = []
    for bridge_name, bridge in sorted(bridges.items()):
        child = bridge['child']
        parent_targets = bridge['parent_targets']

        blocks.append(emit_bridge_model(bridge_name, child, parent_targets))

        for parent in parent_targets:
            scalar, relation = emit_parent_bridge_fk(bridge_name, parent)
            blocks.append(f'// [parent:{parent}] {scalar.strip()}')
            blocks.append(f'// [parent:{parent}] {relation.strip()}')

        child_scalar, child_relation = emit_child_bridge_fk(bridge_name)
        blocks.append(f'// [child:{child}] {child_scalar.strip()}')
        blocks.append(f'// [child:{child}] {child_relation.strip()}')

    return '\n\n'.join(blocks)


def _inject_into_model_block(content: str, model_name: str,
                              scalar_line: str, relation_line: str,
                              fk_field_name: str) -> str:
    """Inject FK scalar+relation lines into a Prisma model block (idempotent)."""
    pat = re.compile(
        rf'^(model {re.escape(model_name)} \{{)(.*?)(^\}})',
        re.MULTILINE | re.DOTALL,
    )
    m = pat.search(content)
    if not m:
        return content

    body = m.group(2)
    if re.search(rf'^\s+{re.escape(fk_field_name)}\b', body, re.MULTILINE):
        return content  # field already present — idempotent

    lines = body.split('\n')
    insert_before = len(lines)
    for i, line in enumerate(lines):
        if line.strip().startswith('@@'):
            insert_before = i
            break

    new_body = '\n'.join(lines[:insert_before] + [scalar_line, relation_line, ''] + lines[insert_before:])
    return content[:m.start(2)] + new_body + content[m.end(2):]


def _inject_index_into_model_block(content: str, model_name: str, fk_col: str) -> str:
    """Ensure `@@index([fk_col])` exists in a Prisma model block (idempotent).

    Needed for the child-side bridge FK (e.g. `commentable_id` on `comment`),
    which has no `@unique` (unlike the parent-side FK) and so gets no implicit
    index from Prisma/Postgres — see docs/knowledge/prisma-schema-conventions.md.
    """
    pat = re.compile(
        rf'^(model {re.escape(model_name)} \{{)(.*?)(^\}})',
        re.MULTILINE | re.DOTALL,
    )
    m = pat.search(content)
    if not m:
        return content

    body = m.group(2)
    for decl in re.findall(r'@@index\(\s*\[([^\]]+)\]', body):
        if decl.split(',', 1)[0].strip() == fk_col:
            return content  # already indexed — idempotent

    new_body = body.rstrip('\n') + f'\n  @@index([{fk_col}])\n'
    return content[:m.start(2)] + new_body + content[m.end(2):]


def inject_bridge_into_schema(schema_prisma_path: Path, bridges: dict) -> None:
    """Inject bridge models and parent/child FK fields into schema.prisma (idempotent).

    For each bridge:
      1. Injects parent FK scalar + relation into each parent model
      2. Injects child FK scalar + relation into the child model
      3. Appends the bridge model block at the end if not already present
    """
    content = schema_prisma_path.read_text()
    modified = content

    for bridge_name, bridge in sorted(bridges.items()):
        child = bridge['child']
        parent_targets = bridge['parent_targets']

        for parent_name in parent_targets:
            scalar, relation = emit_parent_bridge_fk(bridge_name, parent_name)
            modified = _inject_into_model_block(
                modified, parent_name, scalar, relation, f'{bridge_name}_id'
            )

        child_scalar, child_relation = emit_child_bridge_fk(bridge_name)
        modified = _inject_into_model_block(
            modified, child, child_scalar, child_relation, f'{bridge_name}_id'
        )
        modified = _inject_index_into_model_block(modified, child, f'{bridge_name}_id')

        if f'model {bridge_name} {{' not in modified:
            bridge_block = emit_bridge_model(bridge_name, child, parent_targets)
            modified = modified.rstrip('\n') + f'\n\n{bridge_block}\n'

    if modified != content:
        schema_prisma_path.write_text(modified)
        print(f'  Injected bridge models/FKs → prisma/schema.prisma')


# (template, output path) for the scheduled-task admin page; see nav_config.EXTRA_NAV_PARENT.
_SCHEDULED_TASK_ADMIN_FILES = [
    ('scheduled_task_admin.ts.jinja2', 'lib/scheduled-tasks/admin.ts'),
    ('scheduled_task_admin_actions.ts.jinja2', 'app/[locale]/scheduled_task_run/actions.ts'),
    ('scheduled_task_admin_page.tsx.jinja2', 'app/[locale]/scheduled_task_run/page.tsx'),
    ('scheduled_task_admin_table.tsx.jinja2', 'components/scheduled_task_run/ScheduledTaskRunTable.tsx'),
    # REST form of the same overview and actions, for the native clients.
    ('scheduled_task_runs_route.ts.jinja2', 'app/api/scheduled-task-runs/route.ts'),
    ('scheduled_task_run_action_route.ts.jinja2', 'app/api/scheduled-task-runs/[task]/[action]/route.ts'),
]

_SCHEDULED_TASK_RUN_PRISMA = """// Scheduled-task completion records (generated when the schema declares any
// x-scheduled-task / x-scheduled-tasks entry). One row per (task_id,
// business_date): running -> succeeded | failed, or not_due (task:run-all
// found the task's `interval` not yet due). See lib/scheduled-tasks/run-guard.ts.
enum ScheduledTaskRunStatus {
  running
  succeeded
  failed
  not_due
}

model scheduled_task_run {
  id            String                 @id @default(cuid())
  task_id       String
  business_date DateTime               @db.Date
  status        ScheduledTaskRunStatus
  started_at    DateTime               @default(now()) @db.Timestamptz(0)
  finished_at   DateTime?              @db.Timestamptz(0)
  error_message String?

  @@unique([task_id, business_date])
  @@index([status, business_date])
}
"""


def inject_scheduled_task_run_into_schema(schema_prisma_path: Path) -> None:
    """Append the `scheduled_task_run` completion-record model to schema.prisma
    (idempotent), same injection pattern as `inject_bridge_into_schema`.

    Emitted only when the schema declares at least one scheduled task, so a
    consumer with none gets no table. Generated rather than hand-written into
    the base schema.prisma on purpose: a hand-written base model is silently
    dropped from a consumer's prj/prisma/schema.prisma snapshot by prj:sync.
    """
    if not schema_prisma_path.exists():
        return
    content = schema_prisma_path.read_text()
    if 'model scheduled_task_run {' in content:
        return
    schema_prisma_path.write_text(content.rstrip('\n') + '\n\n' + _SCHEDULED_TASK_RUN_PRISMA)
    print('  Injected scheduled_task_run model → prisma/schema.prisma')


_PAYABLE_PRISMA = """// x-payment record lifecycle (generated when any entity declares
// x-payment: true). One row per payable record: `pending` from the moment the
// record is created until Stripe confirms payment, then `paid` (kept as the
// permanent payment record). A record that is never paid is deleted together
// with its row here. entity_name/record_id point at the paying entity's row by
// value, deliberately without a foreign key, because the table serves every
// x-payment entity at once. expires_at is when the Checkout Session stops
// being payable (null until a session is attached); the reserved
// `payment_reconciliation` scheduled task settles pending rows past it whose
// webhook never arrived. See lib/payment/.
enum PayableStatus {
  pending
  paid
}

model payable {
  id                         String        @id @default(cuid())
  entity_name                String
  record_id                  String
  status                     PayableStatus @default(pending)
  stripe_checkout_session_id String        @unique
  amount                     Int?
  currency                   String        @default("usd")
  created_at                 DateTime      @default(now()) @db.Timestamptz(0)
  paid_at                    DateTime?     @db.Timestamptz(0)
  expires_at                 DateTime?     @db.Timestamptz(0)

  @@unique([entity_name, record_id])
  @@index([status, expires_at])
}
"""

# The region inject_payable_into_schema() owns: from the header comment (or,
# in a schema that dropped the comment, the enum) through the end of the
# `model payable` block.
_PAYABLE_REGION = re.compile(
    r'(?:// x-payment record lifecycle[^\n]*\n(?://[^\n]*\n)*)?'
    r'enum PayableStatus \{[^}]*\}\s*model payable \{[^}]*\}\n?',
)


def inject_payable_into_schema(schema_prisma_path: Path) -> None:
    """Append the `payable` model to schema.prisma (idempotent), same
    injection pattern as `inject_scheduled_task_run_into_schema`.

    Emitted only when at least one entity declares x-payment: true. Generated
    rather than hand-written into the base schema.prisma on purpose: a
    hand-written base model is silently dropped from a consumer's
    prj/prisma/schema.prisma snapshot by prj:sync.
    """
    if not schema_prisma_path.exists():
        return
    content = schema_prisma_path.read_text()
    if 'model payable {' in content:
        # A schema.prisma written by an earlier generator carries an older
        # payable model (before Issue #789 it had no expires_at). Replace the
        # generated region so the column and index reach existing apps; the
        # consumer writes the migration, as for the first injection.
        if _PAYABLE_PRISMA in content:
            return
        updated, count = _PAYABLE_REGION.subn(lambda _m: _PAYABLE_PRISMA, content, count=1)
        if count == 0:
            raise SystemExit(
                'prisma/schema.prisma declares `model payable` in a shape generate.py does not '
                'recognise (it expects the generated PayableStatus enum followed by the model). '
                'Remove the hand-written payable model and enum and re-run generate-code.'
            )
        schema_prisma_path.write_text(updated)
        print('  Updated payable model → prisma/schema.prisma')
        return
    schema_prisma_path.write_text(content.rstrip('\n') + '\n\n' + _PAYABLE_PRISMA)
    print('  Injected payable model → prisma/schema.prisma')


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------

def _render(env: Environment, template_name: str, ctx: dict) -> str:
    tmpl = env.get_template(template_name)
    return tmpl.render(**ctx)


# cmd_592's exactRe() helper (test_spec.cy.ts.jinja2) is defined whenever an
# entity has self-ref deps, but it's only *called* under several independent
# per-relation conditions (after_create_id_is_expr, flatten_test_rels, etc.)
# that don't all coincide for every entity with self-ref deps (e.g.
# approval_flow: has_self_ref_deps=True but none of the call-site conditions
# fire) — a bare `has_self_ref_deps` guard on the definition alone leaves it
# unused (cmd_607, TS6133/no-unused-vars). Rather than duplicate every
# call-site guard in Python to gate the definition precisely, strip the
# helper post-render if the file ends up with no actual call — self-healing
# as call-site conditions evolve, instead of drifting out of sync with them.
#
# Anchored on the function signature, not the preceding comment (cmd_618):
# cmd_614 widened exactRe from self-ref-only to all entities and rewrote the
# comment prose to match ("A self-referential dependency record" ->
# "A dependency record's display name can share a substring with another"),
# which would have silently desynced a comment-anchored regex — the strip
# would stop matching, `remainder == content` would trip the safety
# fallback, and the pre-cmd_607 lint debt (83 warnings) would silently
# return with no error, no test failure, just a quietly-passing gate that
# had stopped doing its job. The function signature is the part of this
# block least likely to change independently of the mechanism itself.
_EXACT_RE_HELPER_RE = re.compile(
    r'\n\n(?://[^\n]*\n)*'
    r"function exactRe\(text: string\): RegExp \{\n"
    r"  return new RegExp\('\^' \+ text\.replace\(/\[\.\*\+\?\^\$\{\}\(\)\|\[\\\]\\\\\]/g, '\\\\\$&'\) \+ '\$'\);\n"
    r'\}\n'
)


def _strip_unused_exact_re_helper(content: str) -> str:
    if 'function exactRe(text: string): RegExp {' not in content:
        return content
    remainder = _EXACT_RE_HELPER_RE.sub('', content, count=1)
    if remainder == content:
        # The signature literal is present but the surrounding shape (return
        # statement formatting, comment block) diverged from what
        # _EXACT_RE_HELPER_RE expects (cmd_618: this used to `return
        # content` here silently — exactly how cmd_614's comment rewrite
        # went undetected). A shape mismatch means this function has
        # stopped doing its job; fail loudly at generate-code time instead
        # of shipping quietly-broken output.
        raise RuntimeError(
            "_strip_unused_exact_re_helper: found 'function exactRe(...)' but "
            '_EXACT_RE_HELPER_RE did not match the surrounding block — the '
            'comment/return-statement shape has diverged from what the regex '
            'expects. Update _EXACT_RE_HELPER_RE to match the current '
            'test_spec.cy.ts.jinja2 output.'
        )
    if 'exactRe(' in remainder:
        return content  # still called elsewhere in the file — keep the definition
    return remainder


# cmd_607: cypress spec templates seed dependency/record fixtures via
# `cy.task(...).then((records) => { ... })` / `.then((deps) => { ... })`
# hundreds of times; whether the body actually reads the callback param
# (vs. just sequencing the task, e.g. asserting against a hardcoded seed
# label) depends on which of many independent per-scenario Jinja branches
# rendered — replicating every branch's condition in Python to gate the
# param name precisely would be as much surface area as the template itself,
# and would silently drift out of sync as scenarios are added. Instead,
# brace-match each callback body post-render and prefix the param with `_`
# (the repo's established `no-unused-vars` opt-out, see eslint.config.mjs)
# when it's genuinely never referenced inside — self-healing, and immune to
# future call-site changes in the templates.
#
# The param clause tolerates the real formatting variance already present
# in these templates (cmd_618): optional `async`, arbitrary whitespace, and
# an optional TS type annotation (`.then((res: any) => {`, used throughout
# test_reservation_spec.cy.ts.jinja2) — the original bare `\((\w+)\) => \{`
# matched none of those, so every typed callback silently passed through
# unprocessed. Two shapes are deliberately NOT matched here and are left
# untouched by design, not by accident: no-param `.then(() => {` (nothing
# to prefix) and destructured `.then(({ a, b }) => {` (per-key unused-vars
# handling, a different mechanism entirely). _check_then_callback_coverage()
# below is what tells the difference between "deliberately skipped" and
# "silently missed" — every `.then(` in the file must fall into one of
# these three recognized shapes, or generation fails loudly instead of
# shipping quietly-unprocessed output.
_THEN_CALLBACK_RE = re.compile(
    r'\.then\(\s*(?:async\s+)?'
    r'\(\s*(?P<name>\w+)(?:\s*:\s*[^),]+)?\s*\)'
    r'\s*=>\s*\{'
)

_THEN_CALL_RE = re.compile(r'\.then\(')
_THEN_KNOWN_SHAPE_RE = re.compile(
    r'\.then\(\s*(?:async\s+)?'
    r'(?:'
    r'\(\s*\)|'                                    # no-param
    r'\(\s*\{[^{}]*\}\s*(?::\s*[^),]+)?\s*\)|'      # destructured, optional type
    r'\(\s*\w+(?:\s*:\s*[^),]+)?\s*\)'              # named, optional type
    r')'
    r'\s*=>'
)


def _check_then_callback_coverage(content: str) -> None:
    for m in _THEN_CALL_RE.finditer(content):
        if _THEN_KNOWN_SHAPE_RE.match(content, m.start()):
            continue
        snippet = content[m.start():m.start() + 80].replace('\n', '\\n')
        raise RuntimeError(
            '_prefix_unused_then_callback_params: found a .then( call whose '
            'parameter clause matches none of the recognized shapes '
            '(no-param, destructured, or named with an optional TS type) — '
            f'near: {snippet!r}. Extend _THEN_CALLBACK_RE / '
            '_THEN_KNOWN_SHAPE_RE to cover this shape, or confirm it is a '
            'genuinely new case that needs its own handling.'
        )


def _strip_same_name_then_decls(body: str, name: str) -> str:
    # A nested `.then((records) => {...})` reusing the same param name would
    # shadow the outer one — its own declaration text contains `name` too,
    # which isn't a *use* of the outer binding. Strip every nested
    # declaration matching this name (any async/whitespace/type variant)
    # before checking, so a same-named nested callback can't mask the outer
    # param being genuinely dead.
    def repl(m: re.Match) -> str:
        return '' if m.group('name') == name else m.group(0)

    return _THEN_CALLBACK_RE.sub(repl, body)


def _prefix_unused_then_callback_params(content: str) -> str:
    _check_then_callback_coverage(content)
    out = []
    i = 0
    n = len(content)
    while i < n:
        m = _THEN_CALLBACK_RE.match(content, i)
        if not m:
            out.append(content[i])
            i += 1
            continue
        name = m.group('name')
        body_start = m.end()
        depth = 1
        j = body_start
        quote = None
        line_comment = False
        block_comment = False
        while j < n and depth > 0:
            c = content[j]
            if line_comment:
                if c == '\n':
                    line_comment = False
                j += 1
                continue
            if block_comment:
                if content[j:j + 2] == '*/':
                    block_comment = False
                    j += 2
                    continue
                j += 1
                continue
            if quote:
                if c == '\\':
                    j += 2
                    continue
                if c == quote:
                    quote = None
                j += 1
                continue
            if c == '/' and content[j + 1:j + 2] == '/':
                line_comment = True
                j += 2
                continue
            if c == '/' and content[j + 1:j + 2] == '*':
                block_comment = True
                j += 2
                continue
            if c in ('"', "'", '`'):
                quote = c
                j += 1
                continue
            if c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
            j += 1
        if depth != 0:
            # Unbalanced — bail out and leave the rest of the file untouched
            # rather than risk mangling it.
            out.append(content[i:])
            return ''.join(out)
        body_end = j - 1  # index of the matching '}'
        body = content[body_start:body_end]
        usage_check_body = _strip_same_name_then_decls(body, name)
        used = bool(re.search(rf'\b{re.escape(name)}\b', usage_check_body))
        # Recurse so nested `.then((records) => {...})` blocks inside this
        # body are checked independently of whether the outer param is used.
        body = _prefix_unused_then_callback_params(body)
        prefix = name if used else f'_{name}'
        # Preserve everything matched verbatim (async/whitespace/type
        # annotation) — only the identifier itself changes.
        header = content[i:m.start('name')] + prefix + content[m.end('name'):m.end()]
        out.append(header + body + '}')
        i = j
    return ''.join(out)


# Records every generated file for this run; reset at the top of generate().
_manifest = ManifestRecorder()

# Cross-entity search similarity threshold (Issue #725 fix, part (b)): shared
# by the generated `%` operator predicate (pg_trgm.similarity_threshold reads
# this from a session GUC, not a query argument — see search_helpers.ts.jinja2's
# buildSearchQuery) and the rank scoring expression's GREATEST(similarity(...)).
# A single constant keeps both in sync; there is currently no per-schema
# override. This value (0.3) matches PostgreSQL's own out-of-the-box default
# for the GUC (confirmed via `SHOW pg_trgm.similarity_threshold;`), which is
# why buildSearchQuery does not need to SET it explicitly — see the fix (b)
# regression note in search_helpers.ts.jinja2 (Issue #728 hotfix, P2028).
_SEARCH_SIMILARITY_THRESHOLD = 0.3


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    _manifest.record(path, content, 'overwrite')
    print(f'  Wrote {path}')


def _write_bytes(path: Path, content: bytes) -> None:
    """_write for a binary file (an image copied into the generated tree)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    _manifest.record_bytes(path, content, 'overwrite')
    print(f'  Wrote {path}')


_VERCEL_JSON_DEFAULTS = {
    '$schema': 'https://openapi.vercel.sh/vercel.json',
    'framework': 'nextjs',
    'buildCommand': 'npm run vercel-build',
    'regions': ['sin1'],
}


def _write_vercel_json_crons(path: Path, scheduled_task_entities: list) -> None:
    """Write vercel.json's `crons` array from x-scheduled-task declarations
    (cmd_781) — the only generator-owned key in this otherwise hand-authored
    file. Every other key (framework/buildCommand/...) is read back
    verbatim and left untouched. `crons` is fully replaced, not merged, each
    run, so a task_id removed from the schema also disappears from
    vercel.json — same "no orphaned entries" contract as
    lib/scheduled-tasks/registry.ts. Not routed through `_write`/`_manifest`:
    unlike registry.ts, this file's other keys are meant to be hand-edited —
    the file has no "GENERATED — do not edit" contract as a whole, only this
    one key does.

    `regions` is a second, narrower self-heal (cmd_1080): if an existing
    vercel.json is missing `regions` entirely, it is backfilled with the
    single-region default below. An existing `regions` value — whatever it
    is — is never touched. This is not a path toward multi-region fan-out:
    per cmd_1080, if the single sin1 region hits the Vercel WAF request
    cap, the fix is to raise the cap, not spread load across regions. The
    default here exists only to self-heal a file that was written before
    `regions` existed, or otherwise lost the key.
    """
    if path.exists():
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    else:
        data = dict(_VERCEL_JSON_DEFAULTS)

    regions_added = 'regions' not in data
    if regions_added:
        data['regions'] = list(_VERCEL_JSON_DEFAULTS['regions'])

    crons = [
        {'path': f"/api/scheduled-tasks/{ent['task_id']}", 'schedule': ent['interval']}
        for ent in scheduled_task_entities
        if ent.get('interval')
    ]

    if crons:
        crons_changed = data.get('crons') != crons
        data['crons'] = crons
    else:
        crons_changed = 'crons' in data
        data.pop('crons', None)

    changed = crons_changed or regions_added

    if changed or not path.exists():
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write('\n')
        print(f'  Wrote {path} (crons: {len(crons)})')
    else:
        print(f'  Skipped (up to date) {path} (crons: {len(crons)})')


def _write_stub(path: Path, content: str) -> bool:
    """Write stub only if file does not already exist (user may have customized).

    Returns True only when the stub was newly created by this call (the caller's cue to
    raise an ACTION REQUIRED notice); a skipped or refreshed stub returns False.

    Exception (cmd_413b): if the existing file's content matches a *past*
    pristine render of this same stub (recorded across manifest runs — see
    ManifestRecorder.is_stale_stub), it was never hand-edited — it was just
    left behind by an earlier run before the schema grew a signal (e.g.
    x-approval / an approvable relation) that changes what this stub should
    contain. That case self-heals: we refresh it with today's render instead
    of skipping it forever.
    """
    # Record the pristine stub content whether or not we (re)write it, so cleanup
    # can delete the file iff it still matches a pristine stub (i.e. untouched).
    _manifest.record(path, content, 'stub')
    if path.exists():
        existing_hash = sha256_file(path)
        if existing_hash == sha256_text(content):
            print(f'  Skipped (up to date) {path}')
            return False
        if _manifest.is_stale_stub(path, existing_hash):
            path.write_text(content, encoding='utf-8')
            print(f'  Refreshed (stale stub, schema changed since it was first generated) {path}')
            return False
        print(f'  Skipped (exists) {path}')
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    print(f'  Wrote {path}')
    return True


# Collects reminders about write-once stubs the generator just created. These are
# hand-written extension points the generator cannot fill in; printed as an
# ACTION REQUIRED summary at the end of generate() and reset at its start.
_handwritten_notices: list[str] = []


def _note_stub_created(path: Path, why: str, action: str) -> None:
    _handwritten_notices.append(f'  - {path}\n      {why}\n      -> {action}')


# ---------------------------------------------------------------------------
# Search text_fields auto-derivation helpers
# ---------------------------------------------------------------------------
#
# _derive_text_fields is an alias for helpers.schema_helpers.derive_text_fields
# (imported above) so build_context.py's searchable_text_fields
# (searchXxxOptions autocomplete filter) can share the same exclusion rule
# instead of a hardcoded field list.


def _derive_mention_fields(properties: dict) -> list[str]:
    """Return field names annotated with x-mention: true.

    These fields store @[user_id:uuid] mention syntax and require mention-parser
    utilities at render time. Detected here so Phase 2 templates can use the list.
    """
    return [
        field_name
        for field_name, prop in properties.items()
        if isinstance(prop, dict) and prop.get('x-mention') is True
    ]


def _derive_gdpr_mode_fields(properties: dict) -> dict[str, str]:
    """Return a mapping of field_name -> x-gdpr-mode for fields that have the annotation.

    Fields without x-gdpr-mode are not included; callers should default to 'both'.
    """
    return {
        field_name: prop.get('x-gdpr-mode', 'both')
        for field_name, prop in properties.items()
        if isinstance(prop, dict) and prop.get('x-gdpr-mode') is not None
    }


def _get_model_gdpr_mode(model_def: dict) -> str:
    """Return the model-level x-gdpr-mode value, defaulting to 'both'."""
    return model_def.get('x-gdpr-mode', 'both')


def _get_primary_display_field(entity_defs: list) -> str | None:
    """Return the x-display.table primary field from the first definition that has one."""
    for defn in entity_defs:
        if not isinstance(defn, dict):
            continue
        x_display = defn.get('x-display') or {}
        table = x_display if isinstance(x_display, list) else x_display.get('table')
        if not table:
            continue
        for col in table:
            if not isinstance(col, dict):
                continue
            for col_name, col_cfg in col.items():
                if isinstance(col_cfg, dict) and col_cfg.get('primary'):
                    return col_name
    return None


def _append_no_page_child(
    lst: list, child_name: str, parent_id_field: str,
    text_fields: list, child_base_def: dict
) -> None:
    """Build no_page_child context dict and append to lst.

    All field references are qualified with the `child.` alias — the child
    subquery JOINs "child" against "parent", and unqualified column names
    (e.g. `name`) are ambiguous whenever the parent table has a same-named
    column (e.g. dashboard.name vs dashboard_widget.name).
    """
    ts_parts = " || ' ' || ".join(f"COALESCE(child.{f}, '')" for f in text_fields)
    sim_exprs = ', '.join(f"similarity(COALESCE(child.{f}, ''), ${{q}})" for f in text_fields)
    # Issue #725 fix (b): the `%` operator (not the `similarity(a, b) >
    # threshold` function-call form) is the only form pg_trgm's planner
    # recognizes as trgm-GIN-index-optimizable — confirmed via EXPLAIN
    # ANALYZE (cmd_1162 Phase 2). The threshold itself comes from the
    # `pg_trgm.similarity_threshold` session GUC, which already defaults (at
    # the PostgreSQL level) to _SEARCH_SIMILARITY_THRESHOLD — see
    # search_helpers.ts.jinja2's buildSearchQuery for why no explicit SET is
    # needed.
    sim_where = ' OR '.join(
        f"COALESCE(child.{f}, '') % ${{q}}" for f in text_fields
    )
    bigm_fields = text_fields  # default: same as text_fields
    bigm_where = ' OR '.join(
        f"COALESCE(child.{f}, '') ILIKE '%' || ${{q}} || '%'" for f in bigm_fields
    )
    bigm_sim_exprs = ', '.join(
        f"CASE WHEN COALESCE(child.{f}, '') ILIKE '%' || ${{q}} || '%'"
        f" THEN 1.0 ELSE 0.0 END::float8"
        for f in bigm_fields
    )
    child_primary = _get_primary_display_field([child_base_def])
    snippet_raw = child_primary if (child_primary and child_primary in text_fields) else text_fields[0]
    snippet = f"child.{snippet_raw}"

    lst.append({
        'child_name':                 child_name,
        'parent_id_field':            parent_id_field,
        'text_fields':                text_fields,
        'snippet_field':              snippet,
        'ts_vector_fields_sql':       ts_parts,
        'similarity_fields_sql':      sim_exprs,
        'similarity_where_sql':       sim_where,
        'bigm_where_sql':             bigm_where,
        'bigm_similarity_fields_sql': bigm_sim_exprs,
    })


def pool_relation_target(pool_entity: str, field_name: str, schema: dict) -> str | None:
    """The entity targeted by `field_name` (a many-to-one FK) on `pool_entity`.

    cmd_546: used to resolve the item-master entity a ledger domain's
    `item_field` targets (e.g. inventory.product_id -> 'item'), and the
    location entity its `location_field` targets — both schema-derived
    instead of a literal `'product'` / `'location'` entity-name comparison,
    which is what makes `detect_product_id_field` below (and the
    `tx.<entity>.findFirst` lookups in the ledger_* stub / split_action_route
    templates) entity-name-independent.
    """
    pool_props = get_entity_properties(pool_entity, schema) or {}
    rel = (pool_props.get(field_name) or {}).get('x-relationship') or {}
    return rel.get('target')


def detect_product_id_field(props: dict, pool_item_target: str | None) -> str | None:
    """Many-to-one FK on the split entity pointing at the same item-master
    entity the ledger domain's `item_field` (on the pool entity) references,
    for split auto-allocate queries and lot/product-mismatch validation.

    Resolves the target entity via `pool_item_target` (schema-derived, see
    `pool_relation_target`) instead of a literal `target == 'product'`
    comparison — the previous literal comparison silently returned None
    (disabling these checks with no error, no warning) for any consumer
    naming the item-master entity something other than `product` (e.g.
    `item` — see proj_g's goods_receipt_line).
    """
    if not pool_item_target:
        return None
    for prop_name, prop_def in props.items():
        rel = (prop_def or {}).get('x-relationship') or {}
        if rel.get('type') == 'many-to-one' and rel.get('target') == pool_item_target:
            return prop_name
    return None


def _ledger_stub_field_vars(domain: dict, schema: dict) -> dict:
    """Template context for the pool entity's item/location/lot/expiration
    columns, shared by the ledger_write/move/adjust once-stub templates and
    the split_action_route template (see the `pool_*` context vars built
    alongside `_ledger_domain_vars` in the x-splittable loop below).

    cmd_562: location_field is an id-FK on both the pool and ledger entities
    (same shape as item_field), so the ledger row write is a plain id copy —
    no display-string rendering, no reverse lookup, no relation include.
    This removes the `pool_location_label_exprs`/`pool_location_label_field`/
    `pool_location_relation`/`pool_location_target_entity` machinery cmd_550
    (PR #269) built to fix the previous denormalized-string design; that
    whole design (and its fix) is obsolete once the column is an id itself.

    cmd_991: pool_bin_field is OPT-IN (None when the domain doesn't
    declare binField) — every template site that reads it is guarded by
    `{% if pool_bin_field %}`, so a consumer that never declares binField
    renders byte-identical output to before this key existed.
    """
    return {
        'pool_item_field': domain['item_field'],
        'pool_location_field': domain['location_field'],
        'pool_lot_field': domain['lot_field'],
        'pool_expiration_field': domain['expiration_field'],
        'pool_bin_field': domain.get('bin_field'),
    }


def _entity_is_write_reachable(entity_name: str, defs: dict) -> bool:
    """True if entity_name's own field values can be written by some
    ancestor entity's nested create/update, i.e. it is a one-to-many list
    child that is neither independent (own new/edit/delete write path,
    shown read-only on the parent form and excluded from the parent's
    nested write body -- see build_context.py's `embedded_ch`/`write_ch`
    filters, `c['nested_writable']`) nor use_connect (a many-to-many or
    nullable-FK list child, which only connects/sets existing ids -- no
    field-value write at all).

    Mirrors build_context.py's `_build_child_data`/`embedded_ch`/`write_ch`
    computation without needing the full ctx-building pipeline -- this runs
    earlier, in generate()'s definitions-scan pass, before any ctx exists.
    Corrected (cmd_1098): independence is decided by whether the entity can
    write itself via new/edit/delete (child_has_own_write_capability), not
    by whether it merely has an x-generate block at all -- a list/view-only
    entity (new/edit/delete all False) has no write path of its own and
    stays reachable through an ancestor's nested create/update. And, same
    as `nested_writable`'s `or approval_indexed` term (issue #609): even an
    entity that IS independently write-capable stays reachable through a
    SPECIFIC ancestor relation that is approval-indexed
    (get_approval_lines_props) for that ancestor -- such a relation is
    always nested-created together with its parent by contract (see
    _build_approval_lines_pre_create_code), regardless of the child's own
    write capability.

    Does not special-case many-to-many list children (no schema in current
    use combines x-approval with an m2m list-child relationship); treated
    the same as any other list child here, since a m2m child is always
    use_connect and so is already excluded via is_optional_fk_to_parent's
    fallback returning False only for a genuinely non-nullable FK -- an m2m
    child has no such column at all (bridge table), which would
    misclassify it as a required FK if one ever appeared. Flagged as a
    known gap rather than silently assumed safe.
    """
    own_key = f'__{entity_name}'
    own_def = defs.get(own_key) or {}
    # x-generate lives on the BARE definitions key after
    # build_user_schema.py's transform, not on the '__'-prefixed raw def
    # (confirmed empirically: __inventory_movement.get('x-generate') is
    # None in the real generated_json_schema.yaml; generate.py's own
    # search_entities() reads it the same way, defs['definitions'].get(bare)
    # falling back to the '__'-prefixed form only when the bare key is
    # missing -- generate.py:~2170).
    own_x_generate = (defs.get(entity_name) or {}).get('x-generate') or own_def.get('x-generate') or {}
    entity_is_independent = child_has_own_write_capability(own_x_generate)
    own_props = own_def.get('properties') or {}
    for other_key, other_def in defs.items():
        if not other_key.startswith('__') or other_key == own_key:
            continue
        other_name = other_key[2:]
        matching_props = [
            p_name for p_name, p in (other_def.get('properties') or {}).items()
            if isinstance(p, dict) and p.get('type') == 'array'
            and (p.get('items') or {}).get('$ref', '').rsplit('/', 1)[-1] == entity_name
        ]
        if not matching_props:
            continue
        fk_props = get_parent_fk_props(own_def, other_name) & set(own_props)
        if not fk_props:
            continue
        if is_optional_fk_to_parent(own_def, other_name):
            continue
        if not entity_is_independent:
            return True
        approval_lines_props = set(get_approval_lines_props(other_def, other_name, {'definitions': defs}))
        if approval_lines_props & set(matching_props):
            return True
    return False


def _validate_x_approval_combinations(
    entity_name: str, x_approval: dict, entity_props: dict, is_editable: bool,
) -> None:
    """Fail-closed structural checks on an entity's x-approval clause
    combination (cmd_865). Runs once per x-approval-declaring entity, before
    any approval-related file is generated from it.

    Combination truth table (subtask_865b task YAML, 2026-08-29 14:37
    amendment -- this single table supersedes the three earlier separate
    checks it replaced, which are no longer implemented on their own):

    Axes: S=submit_on declared, W=on_withdrawn declared, T=on_rejected
    terminal (on_rejected absent counts as T=False -- matches
    isTerminalReject()'s runtime behavior, which only ever returns true for
    a model that declared on_rejected.terminal: true), E=is_editable
    (editable via ANY generated write path -- see _entity_is_write_reachable
    for what counts as a write path beyond the entity's own x-generate.edit).

    Rule: S=True is valid unconditionally (all 8 W/T/E combinations). S=False
    is valid ONLY for exactly W=False, T=True, E=False; every other S=False
    combination is rejected -- see subtask_865a's report (harm_cases and the
    truth table's own reasoning column) for why each forbidden combination
    is unsafe (a resubmission dead end, or unguarded post-submission edits).

    Duplicate-value check (kept independent of the table above; see
    subtask_865a's report for the full design): the same (field, resolved
    value) pair used by 2+ distinct declarations among submit_on/
    on_approved.set_fields/on_rejected.set_fields/on_withdrawn.set_fields --
    e.g. a rejection or withdrawal writing a field back to submit_on's own
    value re-triggers the update-side edge trigger, creating an approval
    round in an infinite loop.
    """
    submit_on_raw = x_approval.get('submit_on') or {}
    on_rejected = x_approval.get('on_rejected') or {}
    on_approved = x_approval.get('on_approved') or {}
    on_withdrawn = x_approval.get('on_withdrawn') or {}

    submit_on_present = bool(submit_on_raw)
    on_withdrawn_present = bool(on_withdrawn)
    on_rejected_terminal = bool(on_rejected.get('terminal', False))

    if not submit_on_present and not (
        not on_withdrawn_present and on_rejected_terminal and not is_editable
    ):
        reasons = []
        if on_withdrawn_present:
            reasons.append(
                "on_withdrawn is declared -- a withdrawn row can never resubmit "
                "without submit_on"
            )
        if not on_rejected_terminal:
            reasons.append(
                "on_rejected.terminal is not true (or on_rejected is absent) -- "
                "a rejected row can never resubmit and is not terminal either"
            )
        if is_editable:
            reasons.append(
                "the entity is editable via a generated write path (its own "
                "edit endpoint, or nested writes from an ancestor entity's "
                "create/update) -- with no submit_on there is no approval "
                "lockdown to stop the request's content being rewritten "
                "after submission"
            )
        raise ValueError(
            f"{entity_name}: x-approval.submit_on is absent. This is only allowed when "
            f"x-approval.on_withdrawn is NOT declared, x-approval.on_rejected.terminal is "
            f"true, and the entity is not editable via any generated write path. "
            f"Violated: " + "; ".join(reasons)
        )

    # Duplicate-value check: same (field, resolved value) pair across 2+ distinct clauses.
    value_registry: dict[tuple[str, str], set[str]] = {}
    if submit_on_raw:
        resolved_so = _resolve_set_fields(entity_props, submit_on_raw)
        for f, v in resolved_so.items():
            value_registry.setdefault((f, str(v)), set()).add('submit_on')
    for f, v in _resolve_set_fields(entity_props, on_approved.get('set_fields') or {}).items():
        value_registry.setdefault((f, str(v)), set()).add('on_approved')
    for f, v in _resolve_set_fields(entity_props, on_rejected.get('set_fields') or {}).items():
        value_registry.setdefault((f, str(v)), set()).add('on_rejected')
    for f, v in _resolve_set_fields(entity_props, on_withdrawn.get('set_fields') or {}).items():
        value_registry.setdefault((f, str(v)), set()).add('on_withdrawn')

    for (field, value), clauses in value_registry.items():
        if len(clauses) > 1:
            raise ValueError(
                f"{entity_name}: x-approval field '{field}' maps to value "
                f"'{value}' in multiple declarations: {sorted(clauses)}. Each approval "
                f"state transition must target a distinct value to avoid ambiguous or "
                f"self-retriggering state machine behavior. Conflicting declarations: "
                f"{{{field!r}: {value!r}}} appears in {sorted(clauses)}."
            )


# ---------------------------------------------------------------------------
# Mobile (Expo) target
# ---------------------------------------------------------------------------
# Renders the Expo Router project under <out>/mobile. Navigation (footer tabs
# and the drill-down tree) is built from the same source as the desktop
# sidebar -- see mobile_nav.py. Templates live under templates/mobile/.

_MOBILE_STATIC_TEMPLATES = [
    ('package.json.jinja2', 'package.json'),
    ('app.json.jinja2', 'app.json'),
    ('app.config.js.jinja2', 'app.config.js'),
    ('eas.json.jinja2', 'eas.json'),
    ('tsconfig.json.jinja2', 'tsconfig.json'),
    ('babel.config.js.jinja2', 'babel.config.js'),
    ('env.d.ts.jinja2', 'env.d.ts'),
    ('lib/token-storage.ts.jinja2', 'lib/token-storage.ts'),
    ('lib/api-base.ts.jinja2', 'lib/api-base.ts'),
    ('lib/prefs.ts.jinja2', 'lib/prefs.ts'),
    ('lib/locale.tsx.jinja2', 'lib/locale.tsx'),
    ('lib/nav.ts.jinja2', 'lib/nav.ts'),
    ('lib/nav-tree.ts.jinja2', 'lib/nav-tree.ts'),
    ('lib/nav-context.tsx.jinja2', 'lib/nav-context.tsx'),
    ('lib/_errors.ts.jinja2', 'lib/_errors.ts'),
    ('lib/authz.ts.jinja2', 'lib/authz.ts'),
    ('lib/entity-http.ts.jinja2', 'lib/entity-http.ts'),
    ('lib/label-spec.ts.jinja2', 'lib/label-spec.ts'),
    ('components/native/FieldInput.tsx.jinja2', 'components/native/FieldInput.tsx'),
    ('components/native/RelationPicker.tsx.jinja2', 'components/native/RelationPicker.tsx'),
    ('components/native/ApprovalSection.tsx.jinja2', 'components/native/ApprovalSection.tsx'),
    ('components/native/SplitSection.tsx.jinja2', 'components/native/SplitSection.tsx'),
    ('components/NavIcon.tsx.jinja2', 'components/NavIcon.tsx'),
    ('components/FooterBar.tsx.jinja2', 'components/FooterBar.tsx'),
    ('components/Header.tsx.jinja2', 'components/Header.tsx'),
    ('app/_layout.tsx.jinja2', 'app/_layout.tsx'),
    ('app/login.tsx.jinja2', 'app/login.tsx'),
    ('app/(app)/_layout.tsx.jinja2', 'app/(app)/_layout.tsx'),
    ('app/(app)/index.tsx.jinja2', 'app/(app)/index.tsx'),
    ('app/(app)/section/[slug].tsx.jinja2', 'app/(app)/section/[slug].tsx'),
    ('app/(app)/entity/[name].tsx.jinja2', 'app/(app)/entity/[name].tsx'),
    ('app/(app)/entity/[name]/new.tsx.jinja2', 'app/(app)/entity/[name]/new.tsx'),
    ('app/(app)/entity/[name]/[id].tsx.jinja2', 'app/(app)/entity/[name]/[id].tsx'),
    ('app/(app)/entity/[name]/[id]/edit.tsx.jinja2', 'app/(app)/entity/[name]/[id]/edit.tsx'),
    # Built-in audit log screens (read-only; reached from the nav link mobile_nav adds).
    ('audit_log/mobile_client.ts.jinja2', 'lib/audit_log/mobile_client.ts'),
    ('audit_log/format.ts.jinja2', 'components/audit_log/format.ts'),
    ('audit_log/List.tsx.jinja2', 'components/audit_log/List.tsx'),
    ('audit_log/View.tsx.jinja2', 'components/audit_log/View.tsx'),
]

# Direct attachment fields: written only when some mobile entity has one (it adds the file picker dependency).
# The upload helpers are shared with the bridge attachment list, so they are written for either.
_MOBILE_ATTACHMENT_TEMPLATES = [
    ('lib/attachment-http.ts.jinja2', 'lib/attachment-http.ts', ('has_attachment', 'has_bridge_attachment')),
    ('components/native/AttachmentInput.tsx.jinja2', 'components/native/AttachmentInput.tsx', ('has_attachment',)),
    ('components/native/AttachmentList.tsx.jinja2', 'components/native/AttachmentList.tsx', ('has_bridge_attachment',)),
    # The props the hand-written components receive; written only when some entity mounts one.
    ('lib/custom-component.ts.jinja2', 'lib/custom-component.ts', ('has_custom_components',)),
]

# Scheduled task administration screens: written only when the schema declares a task.
_MOBILE_SCHEDULED_TASK_TEMPLATES = [
    ('scheduled_task_run/mobile_client.ts.jinja2', 'lib/scheduled_task_run/mobile_client.ts'),
    ('scheduled_task_run/List.tsx.jinja2', 'components/scheduled_task_run/List.tsx'),
]

# Namespaces of messages/<locale>.json the native entity screens read.
_MOBILE_MESSAGE_NAMESPACES = ('Common', 'Errors', 'ValidationMessages', 'Payment', 'ReactionType', 'ApprovalRequestStatus', 'ScheduledTaskRun', 'Search')

# Single keys of the namespaces too large to ship whole (`Fields` holds every field label, `EntityLabel`
# every entity name): the comment thread, the approval section and the built-in audit log screens read these.
# The labels of the entity screens' own fields and the entity names are added per app (`mobile_label_keys`).
_MOBILE_MESSAGE_KEYS = {
    'EntityLabel': ('auditLog',),
    'Fields': (
        'comments', 'approvalRequests', 'approve', 'reject', 'withdraw', 'message', 'images', 'attachments',
        'action', 'actorUser', 'created_at', 'metadata', 'targetId', 'targetTable',
    ),
}


def _render_timezone_ts(env: Environment) -> str:
    """lib/_timezone.ts: the Timezone enum values and their IANA names (shared by Web and mobile)."""
    return _render(env, 'timezone.ts.jinja2', {'timezones': TIMEZONES, 'default_member': DEFAULT_MEMBER})


def mobile_label_keys(mobile_specs: list[dict]) -> dict[str, tuple[str, ...]]:
    """The `Fields` and `EntityLabel` keys the entity screens look up, by namespace (without the prefix).

    Every field label (including child-row fields, the list-only relation columns and the split section's
    fields) and every entity name; `x-entity-select` option words are `EntityLabel` keys too.
    """
    keys: dict[str, set[str]] = {'Fields': set(), 'EntityLabel': set()}

    def add(dotted: str | None) -> None:
        if not dotted or '.' not in dotted:
            return
        namespace, key = dotted.split('.', 1)
        if namespace in keys:
            keys[namespace].add(key)

    def add_field(f: dict) -> None:
        add(f.get('label_key'))
        for option_key in f.get('option_label_keys', []):
            add(option_key)
        for row in f.get('row_fields') or []:
            add_field(row)

    for spec in mobile_specs:
        add(spec.get('title_key'))
        for f in [*spec['fields'], *spec.get('relation_columns', []), *((spec.get('split') or {}).get('parts') or [])]:
            add_field(f)
        add((spec.get('split') or {}).get('quantity_label_key'))
    return {ns: tuple(sorted(v)) for ns, v in keys.items()}


def _mobile_messages_json(messages: dict, entity_label_keys: tuple[str, ...] = (), field_keys: tuple[str, ...] = ()) -> str:
    """The messages the app ships. `entity_label_keys` adds EntityLabel words (the entity names of the screens
    and of the options an `x-entity-select` field offers) and `field_keys` the Fields words of the screens'
    field labels, on top of the single keys every app reads."""
    keys_by_ns = {
        'EntityLabel': (*_MOBILE_MESSAGE_KEYS['EntityLabel'], *entity_label_keys),
        'Fields': (*_MOBILE_MESSAGE_KEYS['Fields'], *field_keys),
    }
    return json.dumps({
        locale: {
            **{ns: bundle[ns] for ns in _MOBILE_MESSAGE_NAMESPACES if isinstance(bundle.get(ns), dict)},
            **{
                ns: {k: bundle[ns][k] for k in keys if k in bundle[ns]}
                for ns, keys in keys_by_ns.items() if isinstance(bundle.get(ns), dict)
            },
        }
        for locale, bundle in messages.items()
    }, indent=2, ensure_ascii=False)


def resolve_mobile_create_forms(mobile_specs: list[dict]) -> None:
    """Attach the target's create form to every `x-create-inline` field that can open one.

    The "Create new" control opens the target's own native form, so it exists only when the
    target has native screens with a create form; a field whose target keeps the placeholder
    screen stays a plain picker (the Web form still offers the dialog).
    """
    by_name = {spec['name']: spec for spec in mobile_specs}
    for spec in mobile_specs:
        for field in spec['fields']:
            if not field.get('create_inline'):
                continue
            target = by_name.get(field['target'])
            if target and target['can_new']:
                field['create_form'] = {'name': target['name'], 'pascal': target['pascal']}
            else:
                print(f"  Mobile: {spec['name']}.{field['key']} declares x-create-inline but "
                      f"{field['target']} has no native create form; the picker offers no \"Create new\"")


def resolve_mobile_view_links(mobile_specs: list[dict]) -> None:
    """Mark every relation field whose target has a native detail screen, so its value links to the record.

    A related record is reached at `/entity/<target>/<id>`, which exists only when the target is a mobile
    entity with a view screen; a target that is not (embedded children, bridge internals, entities kept on
    the placeholder screen) stays plain text. Like the Web reference field, the link is not hidden from a
    reader who may not see the record: the target screen answers for itself.
    """
    viewable = {spec['name'] for spec in mobile_specs if spec['can_view']}
    for spec in mobile_specs:
        for field in spec['fields']:
            if field['kind'] in ('relation', 'relation_many') and field.get('target') in viewable:
                field['view_link'] = True


def _mobile_field_json(f: dict) -> dict:
    """A field entry of the mobile spec as the `FieldSpec` the app reads."""
    return {
        'key': f['key'], 'label': f['label'], **({'labelKey': f['label_key']} if f.get('label_key') else {}),
        'kind': f['kind'], 'required': f['required'],
        'readonly': f['readonly'], 'options': f['options'], 'optionLabels': f.get('option_labels', []), 'optionLabelKeys': f.get('option_label_keys', []), 'numericEnum': f.get('numeric_enum', False),
        **(
            {
                'target': f['target'], 'labelField': f['label_field'], 'relationName': f['relation_name'],
                'bodyKey': f['body_key'], 'contextFields': f['context_fields'],
            }
            if 'target' in f else {}
        ),
        # A direct attachment field names where the REST detail embeds the row and what the write body carries.
        **({'relationName': f['relation_name'], 'bodyKey': f['body_key']} if f['kind'] == 'attachment' else {}),
        **({'createInline': True} if f.get('create_form') else {}),
        **({'viewLink': True} if f.get('view_link') else {}),
        # A hand-written component draws the field (upsert: the input, view: the detail display).
        **({'custom': f['custom']} if f.get('custom') else {}),
        **({'writeOnly': True} if f.get('write_only') else {}),
        **({'defaultValue': f['default_value']} if 'default_value' in f else {}),
        # A blank value of a non-nullable column: sent as '' (text) or left out (the server keeps the default).
        **({'blankValue': f['blank_value']} if f.get('blank_value') else {}),
        # A one-to-many child collection: the row editor draws these fields for each row.
        **(
            {'relationName': f['relation_name'], 'bodyKey': f['body_key'], 'rowFields': [_mobile_field_json(r) for r in f['row_fields']]}
            if f['kind'] == 'child_rows' else {}
        ),
    }


def generate_mobile_entity(spec: dict, ctx: dict, schema: dict, mobile_dir: Path, env: Environment) -> None:
    """Render one entity's native screens under mobile/.

    The shared hooks (use_entity_form, use_entity_capabilities) and the pure
    form_validation module are rendered from the same templates and contexts the
    Web screens use, so the mobile screens call the same logic.
    """
    name = spec['name']
    has_form_hook = spec['can_new'] or spec['can_edit']
    split = spec.get('split')
    spec_ctx = {
        **spec,
        'const_name': name.upper(),
        'fields_json': json.dumps([_mobile_field_json(f) for f in spec['fields']], indent=2),
        'split_json': json.dumps(
            {
                'quantityField': split['quantity_field'],
                'quantityLabel': split['quantity_label'],
                'quantityLabelKey': split['quantity_label_key'],
                'parts': [_mobile_field_json(f) for f in split['parts']],
                'contextFields': split['context_fields'],
            },
            indent=2,
        ) if split else 'null',
        'list_keys_json': json.dumps(spec['list_keys']),
        'relation_columns_json': json.dumps([_mobile_field_json(f) for f in spec['relation_columns']], indent=2),
        'sort_keys_json': json.dumps(spec['sort_keys']),
        'filter_keys_json': json.dumps(spec['filter_keys']),
        'search_keys_json': json.dumps(spec['search_keys']),
        'reaction_types_json': json.dumps((spec.get('comments') or {}).get('reaction_types', [])),
        'has_form_hook': has_form_hook,
        # Fields whose picker offers "Create new" (x-create-inline), each with its target's create form.
        'create_fields': [f for f in spec['fields'] if f.get('create_form')],
        # Direct attachment fields: the form keeps each field's attachment row, the detail screen links to the file.
        'attachment_fields': [f for f in spec['fields'] if f['kind'] == 'attachment'],
        # One-to-many child collections: the form checks each row's required fields before it sends the rows.
        'row_fields': [f for f in spec['fields'] if f['kind'] == 'child_rows'],
    }
    lib_dir = mobile_dir / 'lib' / name
    components_dir = mobile_dir / 'components' / name
    _write(lib_dir / 'use_entity_capabilities.ts', _render(env, 'use_entity_capabilities.ts.jinja2', ctx))
    if has_form_hook:
        ups_ctx = {**ctx, **form_upsert_context(ctx, schema)}
        _write(lib_dir / 'use_entity_form.ts', _render(env, 'use_entity_form.ts.jinja2', ups_ctx))
        val_ctx = {**ctx, **build_validation_context(ctx)}
        _write(components_dir / 'form_validation.ts', _render(env, 'form_validation.ts.jinja2', val_ctx))
        _write(components_dir / 'FormUpsert.tsx', _render(env, 'mobile/entity/FormUpsert.tsx.jinja2', spec_ctx))
    _write(lib_dir / 'mobile_client.ts', _render(env, 'mobile/entity/mobile_client.ts.jinja2', spec_ctx))
    if spec['has_approval'] and spec['can_view']:
        # The approval wiring and predicates the Web view calls, rendered / copied unchanged.
        fv_ctx = {**ctx, **form_view_context(ctx, schema)}
        _write(lib_dir / 'use_entity_approval_actions.ts',
               _render(env, 'use_entity_approval_actions.ts.jinja2', fv_ctx))
        predicate = (Path(__file__).resolve().parent.parent / 'lib' / 'approval_request' / 'submit_predicate.ts').read_text(encoding='utf-8')
        _write(mobile_dir / 'lib' / 'approval_request' / 'submit_predicate.ts', predicate)
    _write(components_dir / 'List.tsx', _render(env, 'mobile/entity/List.tsx.jinja2', spec_ctx))
    if spec['can_view']:
        _write(components_dir / 'FormView.tsx', _render(env, 'mobile/entity/FormView.tsx.jinja2', spec_ctx))
    _write_mobile_custom_stubs(spec, mobile_dir, env)


def _write_mobile_custom_stubs(spec: dict, mobile_dir: Path, env: Environment) -> None:
    """Write the native stub of each hand-written component the entity declares, once.

    The stubs render nothing, are never overwritten after a developer edits them, and are announced in
    the ACTION REQUIRED summary when first created. Entity components live in
    `components/<entity>/custom/<Name>.tsx`, field components in `components/<entity>/custom/fields/<Field>.tsx`.
    """
    name = spec['name']
    custom_dir = mobile_dir / 'components' / name / 'custom'
    for comp in spec['custom_component_names']:
        path = custom_dir / f'{comp}.tsx'
        mounted = [screen for screen in ('list', 'view', 'edit') if any(c['name'] == comp for c in spec['custom_components'][screen])]
        if _write_stub(path, _render(env, 'mobile/entity/custom_component_stub.tsx.jinja2', {'component': comp})):
            _note_stub_created(
                path,
                f'Entity "{name}" declares the custom component {comp} (mobile: {", ".join(mounted)}); the native app mounts it but it draws nothing yet.',
                'Implement the native component (props: see mobile/lib/custom-component.ts) and commit the file to '
                'your project SoT so it survives cleanup and a fresh rebuild.',
            )
    for field in spec['custom_fields']:
        comp = to_pascal_case(field['key'])
        path = custom_dir / 'fields' / f'{comp}.tsx'
        targets = [t for t in ('upsert', 'view') if field['custom'].get(t)]
        if _write_stub(path, _render(env, 'mobile/entity/custom_field_stub.tsx.jinja2', {'component': comp})):
            _note_stub_created(
                path,
                f'Field "{name}.{field["key"]}" is drawn by a custom component ({", ".join(targets)}); the native app mounts it but it draws nothing yet.',
                'Implement the native field component (props: see mobile/lib/custom-component.ts) and commit the file to '
                'your project SoT so it survives cleanup and a fresh rebuild.',
            )


def _read_messages(output_dir: Path) -> dict:
    messages: dict = {}
    for lang_file in sorted((output_dir / 'messages').glob('*.json')):
        try:
            messages[lang_file.stem] = json.loads(lang_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
    return messages


def generate_mobile_native_e2e(mobile_specs: list[dict], tabs: list[dict], mobile_dir: Path, env: Environment) -> None:
    """Render the Maestro flows (mobile/e2e/generated/maestro/): one per entity that has native screens.

    The flows come from the specs `build_mobile_entity_spec` admitted, so an entity has a flow exactly when it has
    native screens. Nothing is written when no entity has screens.
    """
    flows = build_mobile_e2e_flows(mobile_specs, tabs)
    if not flows:
        return
    flow_dir = mobile_dir / MOBILE_E2E_FLOW_DIR
    _write(flow_dir / 'subflows' / 'sign_in.yaml', _render(env, 'mobile/e2e/sign_in.yaml.jinja2', {}))
    for name, flow in flows.items():
        _write(flow_dir / f'{name}.yaml', _render(env, 'mobile/e2e/entity_flow.yaml.jinja2', flow))
    print(f'  Mobile native E2E: {len(flows)} Maestro flow(s) -> mobile/{MOBILE_E2E_FLOW_DIR}/')


def generate_mobile_target(
    entities: list, schema: dict, output_dir: Path, env: Environment, has_search: bool,
    mobile_specs: list | None = None, has_mention: bool = False, search_entity_types: list | None = None,
) -> None:
    """Render the Expo Router mobile/ project (footer tabs + drill-down)."""
    release = mobile_settings(schema)
    app_name = mobile_release.DEFAULT_APP_NAME
    messages = _read_messages(output_dir)
    has_scheduled_tasks = schema_declares_scheduled_tasks(schema)
    nav = build_mobile_nav(
        entities, schema, messages, include_audit_log=True, include_scheduled_tasks=has_scheduled_tasks,
    )
    search_label_keys = {t: to_camel_case(t) for t in search_entity_types or []}
    label_keys = mobile_label_keys(mobile_specs or [])
    locales = sorted(messages) or ['en']
    if 'en' in locales:
        locales = ['en'] + [loc for loc in locales if loc != 'en']
    ctx = {
        'app_name': app_name,
        'app_slug': mobile_release.mobile_slug(release),
        # Release settings of x-generator.mobile (Issue #987); see mobile_release.py.
        'app_json': mobile_release.dump(mobile_release.build_app_json(release)).rstrip('\n'),
        'eas_json': mobile_release.dump(mobile_release.build_eas_json(release)).rstrip('\n'),
        **mobile_release.mobile_dependency_flags(release),
        'app_title_json': json.dumps(app_name),
        'tabs_json': json.dumps(nav['tabs'], indent=2, ensure_ascii=False),
        'search_tab_json': json.dumps(nav['search_tab'], indent=2, ensure_ascii=False) if has_search else 'null',
        'locales_json': json.dumps(locales),
        'messages_json': _mobile_messages_json(
            messages,
            tuple(sorted(set(label_keys['EntityLabel']) | set(search_label_keys.values()))),
            label_keys['Fields'],
        ),
        # Search result entity type -> the EntityLabel key naming it on the result row.
        'search_labels_json': json.dumps(search_label_keys, indent=2),
        'entities': mobile_specs or [],
        'has_scheduled_tasks': has_scheduled_tasks,
        'has_payment': any(spec.get('is_payment') for spec in mobile_specs or []),
        # Some entity has a direct attachment field: the app needs the file picker and the upload helpers.
        'has_attachment': any(f['kind'] == 'attachment' for spec in mobile_specs or [] for f in spec['fields']),
        # Some entity owns attachments through the `attachable` bridge: the app needs the upload helper and the list.
        'has_bridge_attachment': any(spec.get('attachments') for spec in mobile_specs or []),
        # Some entity mounts a hand-written component: the app needs the props contract they are written against.
        'has_custom_components': any(spec.get('custom_component_names') or spec.get('custom_fields') for spec in mobile_specs or []),
        # The schema has an `x-mention` field, so the mention user search route exists.
        'has_mention': has_mention,
    }
    mobile_dir = output_dir / 'mobile'
    search_out = mobile_dir / 'app' / '(app)' / 'search.tsx'
    if has_search:
        _write(search_out, _render(env, 'mobile/app/(app)/search.tsx.jinja2', ctx))
    elif search_out.exists():
        search_out.unlink()
    checkout_out = mobile_dir / 'lib' / 'checkout.ts'
    if ctx['has_payment']:
        _write(checkout_out, _render(env, 'mobile/lib/checkout.ts.jinja2', ctx))
    elif checkout_out.exists():
        checkout_out.unlink()
    for tmpl_name, rel_out, needed_by in _MOBILE_ATTACHMENT_TEMPLATES:
        target = mobile_dir / rel_out
        if any(ctx[flag] for flag in needed_by):
            _write(target, _render(env, f'mobile/{tmpl_name}', ctx))
        elif target.exists():
            target.unlink()
    for tmpl_name, rel_out in _MOBILE_STATIC_TEMPLATES:
        _write(mobile_dir / rel_out, _render(env, f'mobile/{tmpl_name}', ctx))
    # Icon and splash images: copied from the repository path x-generator.mobile names, else removed.
    splash = release.get('splash') or {}
    for source, rel_out in ((release.get('icon'), mobile_release.ICON_ASSET),
                            (splash.get('image'), mobile_release.SPLASH_ASSET)):
        target = mobile_dir / rel_out
        if source:
            src = output_dir / source
            if not src.is_file():
                raise SchemaValidationError(
                    f"x-generator.mobile names the image {source!r}, but {src} does not exist "
                    "(paths are relative to the repository root)."
                )
            _write_bytes(target, src.read_bytes())
        elif target.exists():
            target.unlink()
    # The list panel's state and query logic is the Web's own module, copied unchanged so the
    # Web and Expo lists cannot disagree on what a sort, a filter or the search box means.
    _write(mobile_dir / 'lib' / '_list_query.ts',
           (Path(__file__).resolve().parent.parent / 'lib' / '_list_query.ts').read_text(encoding='utf-8'))
    # Date / date-time / time value rules: the Web form and the service guard import the same
    # module, so the mobile inputs and the API agree on what a valid value is.
    _write(mobile_dir / 'lib' / '_date_value.ts',
           (Path(__file__).resolve().parent.parent / 'lib' / '_date_value.ts').read_text(encoding='utf-8'))
    # The time zone enum's IANA mapping is likewise the Web's own module, copied unchanged.
    _write(mobile_dir / 'lib' / '_timezone.ts',
           (Path(__file__).resolve().parent.parent / 'lib' / '_timezone.ts').read_text(encoding='utf-8'))
    for tmpl_name, rel_out in _MOBILE_SCHEDULED_TASK_TEMPLATES:
        target = mobile_dir / rel_out
        if has_scheduled_tasks:
            _write(target, _render(env, f'mobile/{tmpl_name}', ctx))
        elif target.exists():
            target.unlink()
    if any(e.get('comments') for e in ctx['entities']):
        _write(mobile_dir / 'lib' / 'comment-http.ts', _render(env, 'mobile/lib/comment-http.ts.jinja2', ctx))
        _write(mobile_dir / 'lib' / 'comment-composer.ts', _render(env, 'mobile/lib/comment-composer.ts.jinja2', ctx))
        _write(mobile_dir / 'components' / 'native' / 'CommentThread.tsx',
               _render(env, 'mobile/components/native/CommentThread.tsx.jinja2', ctx))
    _write(mobile_dir / 'lib' / 'entity-registry.ts', _render(env, 'mobile/lib/entity-registry.ts.jinja2', ctx))
    _write(mobile_dir / 'lib' / 'messages.ts', _render(env, 'mobile/lib/messages.ts.jinja2', ctx))
    generate_mobile_native_e2e(mobile_specs or [], nav['tabs'], mobile_dir, env)
    print(f'  Mobile: {len(nav["tabs"])} footer tab(s) + search={has_search}'
          f' + {len(ctx["entities"])} entity screen set(s) → mobile/')


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def _raw_properties(entity: dict, schema: dict) -> dict:
    """The raw entity's own properties (column annotations live here)."""
    model = entity['model']
    raw_def = schema['definitions'].get(f'__{model}', {}) or schema['definitions'].get(model, {}) or {}
    return raw_def.get('properties', {}) if isinstance(raw_def, dict) else {}


def _resolve_search_columns(entity: dict, schema: dict, search_default_scope: str,
                            report: bool = False) -> dict | None:
    """The cross-entity search target determination of one entity, or None.

    An entity is a search target per `x-generator.search.default_scope` and
    `x-generate.search` (an `x-audit: true` entity is excluded unless it opts in
    explicitly). Its `text_fields` are the explicit `x-search.text_fields` or the
    auto-derived text columns; `trgm_index_fields` is the union of `text_fields`
    and `bigm_fields`, the columns carrying a `_v2` COALESCE trigram GIN index.
    The list panel search box matches `trgm_index_fields` of the same entity.
    """
    model      = entity['model']
    parent     = entity['parent']
    def_key    = entity['definition_key']
    detail_def = schema['definitions'].get(def_key, {}) or {}
    # base_def: the raw entity backing `model` (properties/x-display/x-audit live here).
    base_def   = schema['definitions'].get(f'__{model}', {}) or schema['definitions'].get(model, {}) or {}

    x_generate_raw = detail_def.get('x-generate') or base_def.get('x-generate') or {}
    explicit_search = x_generate_raw.get('search')  # True, False, or None
    # DP-b: x-audit:true entities default to search=false; requires explicit search:true to opt in
    is_audited = bool(
        detail_def.get('x-audit') is True
        or base_def.get('x-audit') is True
    )
    if search_default_scope == 'all':
        if is_audited and explicit_search is None:
            is_search = False
        else:
            is_search = explicit_search is not False
    else:  # opt_in
        is_search = explicit_search is True
    if not is_search:
        return None

    xsearch = detail_def.get('x-search') or {}
    if 'text_fields' in xsearch:
        # Explicit curated list takes priority
        text_fields = xsearch['text_fields']
    else:
        # DP-1: auto-derive from base entity string properties (noise + sensitive excluded)
        base_props = (base_def if isinstance(base_def, dict) else {}).get('properties', {})
        text_fields = _derive_text_fields(base_props)
        if not text_fields:
            if report:
                print(f'  Search: {parent!r} has no suitable text_fields after exclusion — skipping from UNION')
            return None

    # bigm_fields: fields for Japanese 2-gram search (default: same as text_fields)
    bigm_fields   = xsearch.get('bigm_fields', text_fields)

    # trgm_index_fields: Issue #725 fix (d) — single shared derivation for
    # BOTH GIN-index-provisioning templates (create_gin_indexes.sql.jinja2
    # and db_init.ts.jinja2), which previously indexed two independently
    # named/scoped field sets (text_fields vs. bigm_fields respectively —
    # a drift unrelated to the COALESCE bug those templates share, found
    # while designing this fix). The union of text_fields and bigm_fields
    # guarantees every field either predicate (`%` over text_fields,
    # `ILIKE` over bigm_fields) can reference is covered by an index,
    # regardless of whether an entity overrides `x-search.bigm_fields`
    # narrower OR wider than its `text_fields`. dict.fromkeys(...) dedupes
    # while preserving first-seen order (bigm_fields defaults to the same
    # list object as text_fields, so the common case adds nothing).
    trgm_index_fields = list(dict.fromkeys(text_fields + bigm_fields))

    return {
        'xsearch': xsearch, 'text_fields': text_fields,
        'bigm_fields': bigm_fields, 'trgm_index_fields': trgm_index_fields,
    }


def _security_fk_shape_flags(model: str, entity: dict, schema: dict, filters_by_org: bool,
                             set_checks: list[dict] | None = None) -> dict[str, bool]:
    """Flags for the security matrix's `fk_shape` axis: which kinds of reference to an
    organization-scoped entity `model` holds, directly, in an inline child grid, or as a
    member of a to-many set chosen on it.

    Shapes come from helpers.schema_helpers.fk_reference_shapes. A child's foreign key
    back to its parent is the ownership link, not a reference the user picks, so it is
    left out. The to-many sets are the ones service.ts checks (`set_fk_checks` of the
    build context), counted when their member entity has an organization column.
    Without an organization column nothing is unreachable, so every flag is false.
    """
    kinds = ('many_to_one', 'one_to_one')
    flags = {f'fk_{kind}_{need}': False for kind in kinds for need in ('required', 'optional')}
    flags.update({'fk_inline_required': False, 'fk_inline_optional': False})
    flags.update({'fk_set_many_to_many': False, 'fk_set_one_to_many': False})
    if not filters_by_org:
        return flags
    defs = schema.get('definitions') or {}
    for check in set_checks or []:
        target_def = defs.get(f"__{check['target']}") or defs.get(check['target']) or {}
        if 'organization_id' in (target_def.get('properties') or {}):
            flags[f"fk_set_{check['kind']}"] = True
    for shape in fk_reference_shapes(model, schema).values():
        flags[f'fk_{shape}'] = True
    for child in entity.get('children') or []:
        if child.get('output_type') not in (None, 'list'):
            continue
        if (child.get('relationship') or {}).get('type') == 'many-to-many':
            continue
        for prop, shape in fk_reference_shapes(child['name'], schema).items():
            if prop == f'{model}_id':
                continue
            flags[f"fk_inline_{shape.rsplit('_', 1)[1]}"] = True
    return flags


def generate(schema_path: str, output_dir: str) -> None:
    with open(schema_path) as f:
        schema = yaml.safe_load(f)

    # x-cloud opt-in: only generate cloud artifacts when explicitly enabled
    x_cloud = schema.get('x-cloud', None)
    cloud_enabled = (
        x_cloud is not None
        and x_cloud.get('enabled', False)
        and x_cloud.get('provider') is not None
    )
    cloud_provider = x_cloud.get('provider', '') if x_cloud else ''

    try:
        validate_generator_config(schema)
        validate_schema(schema)
        validate_prisma_indexes(Path(output_dir) / 'prisma' / 'schema.prisma', schema)
        validate_self_only_creator_id_columns(schema, Path(output_dir) / 'prisma' / 'schema.prisma')
        validate_defaults_cross_schema(schema, Path(output_dir) / 'prisma' / 'schema.prisma')
        validate_submit_on_default_matches_prisma(schema, Path(output_dir) / 'prisma' / 'schema.prisma')
        validate_version_of_prisma(schema, Path(output_dir) / 'prisma' / 'schema.prisma')
        validate_attachment_provenance_columns(Path(output_dir) / 'prisma' / 'schema.prisma')
        validate_direct_attachment_prerequisite(schema, Path(output_dir) / 'prisma' / 'schema.prisma')
        validate_direct_attachment_reverse_fields(schema, Path(output_dir) / 'prisma' / 'schema.prisma')
    except SchemaValidationError as exc:
        print(f'\n{exc}', file=sys.stderr)
        sys.exit(1)

    entities = extract_entities(schema)
    if not entities:
        print('No entities found in schema', file=sys.stderr)
        return

    out = Path(output_dir)
    global _manifest
    _manifest = ManifestRecorder(out=out)
    _handwritten_notices.clear()
    # cmd_941 gate (1): populated per-entity below (model == parent only,
    # where service_after_create/update/delete.ts are actually written),
    # checked as a gate at the end of this function once all stubs are on
    # disk — see validate_write_once_stub_asymmetry()'s docstring.
    _stub_asymmetry_entries: list[dict] = []

    env = _make_env()

    # Compute enum label maps — schema defaults overlaid by existing file values
    # (file wins, matching _update_json semantics: existing keys preserved, missing keys
    # filled with schema defaults). This ensures both idempotency and custom-translation
    # compatibility: specs use the same values that the app will render.
    _schema_fields = _collect_field_keys(entities, schema)
    _schema_ns: dict = {}
    for _ns_src in (
        _collect_native_enum_namespaces(schema),
        _collect_custom_component_sections(entities, schema),
    ):
        for _ns_k, _ns_entries in _ns_src.items():
            _schema_ns.setdefault(_ns_k, {}).update(_ns_entries)

    # File-wins overlay: file values take precedence over schema defaults.
    _msg_path = out / 'messages' / 'en.json'
    _file_msgs = None
    if _msg_path.exists():
        with open(_msg_path) as _mf:
            _file_msgs = json.load(_mf)
    _merged_fields, _merged_ns = _merge_file_wins_messages(_schema_fields, _schema_ns, _file_msgs)
    set_messages_fields(_merged_fields)
    set_messages_namespaces(_merged_ns)
    set_entity_labels((_file_msgs or {}).get('EntityLabel'))

    # --- Bridge Prisma schema emission ---
    bridges = _collect_bridges(schema)
    if bridges:
        inject_bridge_into_schema(out / 'prisma' / 'schema.prisma', bridges)
        bridge_additions = build_bridge_prisma_additions(schema)
        _write(out / 'prisma' / 'bridge_additions.prisma', bridge_additions)
        print(f'  Bridge Prisma additions (reference) → prisma/bridge_additions.prisma')

    # Prisma uniqueness facts (@unique / @@unique) for the Cypress populate
    # helpers' find-or-create idempotency. Read after the bridge injection
    # above so freshly injected bridge models are included. Uniqueness is not
    # part of the derived JSON schema (see schema_deriver.collect_unique_columns),
    # so it is threaded in here rather than through `schema`.
    _prisma_models = parse_prisma_schema(out / 'prisma' / 'schema.prisma')
    set_prisma_uniques(collect_unique_columns(_prisma_models))
    # subtask_892d GAP1: registers the same parsed Prisma models for
    # build_context.py's child audit-field (creator_id/updater_id) presence
    # lookups -- see build_context.py's set_prisma_models() docstring.
    set_prisma_models(_prisma_models)

    print(f'Found {len(entities)} entities in {schema_path}')

    # Pre-compute named_constants so entity templates (getters.ts) can use it
    named_constants = extract_named_constants(schema)

    # Per-entity record lookups for the mention candidate search (lib/mention/record_org.ts).
    mention_record_resolvers: list[str] = []
    # Issue #901: per entity, the scalar columns its list no longer sorts or
    # filters by because they have no index; reported after the loop.
    unsearchable_columns: list[tuple[str, list[str]]] = []

    doc_dir = out / 'docs' / 'generated'
    entity_doc_summaries: list[dict] = []
    # OpenAPI 3.1 build artifact (cmd_1154, ai-agent-integration-design.md
    # §7 Stage 1(a)): one entry per entity, collected in the same
    # per-entity loop below (each build_entity_openapi(ctx) call reuses
    # that entity's already-built build_context() data, same convention
    # as entity_doc_summaries just above) and merged into a single
    # docs/generated/openapi.json after the loop finishes.
    openapi_entity_specs: list[dict] = []
    self_only_admin_bypass_entities: list[str] = []
    # Per-entity read-scope facts (organization isolation, x-self-only, x-filter-values) for the
    # dashboard aggregate, which applies the same scope as the entity's own list getters.
    dashboard_access_scopes: dict[str, dict] = {}
    # Per-entity filter allow-list for dashboard widget conditions (Issue #907): the list's own
    # buildFilter inputs, taken from the same per-entity context (generators.dashboard_filter_spec).
    dashboard_filter_specs: dict[str, dict] = {}
    # State-transition gatekeeper table (Issue #696, lib/state_transitions.ts)
    # -- collected across every model in the per-entity loop below (each
    # ctx['state_machine_transitions'] entry already carries the parsed
    # diagram/approval edges build_context() assembles per entity) and
    # rendered once, after the loop, into the single model-unit file --
    # mirrors self_only_admin_bypass_entities just above, not
    # dashboard_catalog (build_dashboard_catalog() re-derives from the raw
    # schema independently; the transition edge derivation is expensive
    # enough, and already done per entity by build_context(), that
    # re-deriving it a second time outside the loop would be wasteful).
    state_transition_entries: list[dict] = []
    # x-payment entities (Issue #775), collected across the loop for the shared
    # lib/payment/ files emitted after it.
    payment_entities: list[dict] = []
    # x-generator.mobile.enabled (default false): the Expo app under mobile/ is opt-in.
    mobile_enabled = mobile_generation_enabled(schema)
    # Entities that get native list / detail / form screens in the Expo app.
    mobile_specs: list[dict] = []
    mobile_ctxs: dict[str, dict] = {}
    # (entity, reason) for each entity that keeps the placeholder screen, reported once the loop ends.
    mobile_ineligible: list[tuple[str, str]] = []
    # Entities with REST routes, hence an options route a mobile relation picker can call.
    api_entities = {e['parent'] for e in entities if (e.get('generate_config') or {}).get('api')}
    # Entities whose get<Entity>Detail() takes a userId (organization scope or x-self-only).
    detail_takes_user_id: dict[str, bool] = {}
    # Entities that can own an attachment, for the authorized attachment route
    # (lib/attachment/access.ts): PascalCase name per entity, and one record per
    # direct-attachment foreign key.
    parent_pascal_by_parent: dict[str, str] = {}
    direct_attachment_owners: list[dict] = []
    # Per-entity flags the security matrix (security_matrix.yaml) evaluates.
    security_entity_flags: dict[str, dict] = {}

    for entity in entities:
        parent     = entity['parent']
        model      = entity['model']
        gen_cfg    = entity.get('generate_config', {})

        can_list   = gen_cfg.get('list', True)
        can_view   = gen_cfg.get('view', True)
        can_new    = gen_cfg.get('new', True)
        can_edit   = gen_cfg.get('edit', True)
        can_delete = gen_cfg.get('delete', True)
        can_api    = gen_cfg.get('api', False)
        can_export = gen_cfg.get('export', True)    # cmd_330

        # invalidate flag: accepts bool or {enabled, handler, module}
        _inv = gen_cfg.get('invalidate', False)
        if isinstance(_inv, dict):
            can_invalidate    = bool(_inv.get('enabled', False))
            invalidate_handler = _inv.get('handler', '')
            invalidate_module  = _inv.get('module', '')
        else:
            can_invalidate    = bool(_inv)
            invalidate_handler = ''
            invalidate_module  = ''

        print(f'\nGenerating: {parent}' + (f' (model: {model})' if model != parent else ''))

        # Paths
        lib_dir        = out / 'lib'        / parent
        components_dir = out / 'components' / parent
        app_dir        = out / 'app' / '[locale]' / parent

        # --- types.ts (uses separate EntityContext dataclass) ---
        types_ctx = build_entity_context(entity, schema)
        _write(lib_dir / 'types.ts', _render(env, 'types.ts.jinja2', asdict(types_ctx)))

        # Base context for all other generators
        ctx = build_context(entity, schema, has_reactions=bool(named_constants))
        if ctx.get('sort_filter_unindexed_fields'):
            unsearchable_columns.append((parent, list(ctx['sort_filter_unindexed_fields'])))
        if ctx.get('mention_record_resolver'):
            mention_record_resolvers.append(ctx['mention_record_resolver'])
        # List panel search box: the entity's search trigram columns (a search target)
        # adjusted by per-column `x-trigram-filter: true/false`; none -> no search box.
        _search_cols = _resolve_search_columns(
            entity, schema, schema.get('x-generator', {}).get('search', {}).get('default_scope', 'opt_in'),
        )
        ctx['trigram_search_fields'] = _resolve_trigram_search_fields(
            _raw_properties(entity, schema), _search_cols['trgm_index_fields'] if _search_cols else [],
        )
        # cmd_846(c): post-approval edit/delete/invalidate lockdown --
        # merged into ctx (not just svc_ctx) so it's available regardless
        # of which downstream block (service.ts vs. the invalidate-only
        # write below) needs it.
        ctx = {**ctx, **approval_lockdown_context(ctx, schema)}
        # Row-level capability endpoint (GET .../capabilities): merged the
        # same way and at the same point as approval_lockdown_context above
        # -- it depends on the same one_to_one_rels list build_context()
        # already resolved, and api_capabilities_route.ts.jinja2 (written
        # further below, alongside api_detail_route.ts.jinja2) needs
        # has_edit_guard/has_delete_guard/lockdown_field from the merge
        # just above as well.
        ctx = {**ctx, **capabilities_context(ctx)}
        # x-payment (Issue #775): merged here so service.ts, the REST route
        # and the Server Action all read the same resolved values.
        ctx = {**ctx, **payment_context(model, schema)}
        # "Save and continue editing" (Issue #832): needs is_payment and
        # has_edit_guard from the merges above, so it is derived last.
        ctx = {**ctx, 'can_continue': can_save_and_continue(ctx)}
        if ctx.get('is_payment') and can_new:
            payment_entities.append({
                'entity_name': parent,
                'module': parent,
                'model': model,
                'pascal_name': ctx['parent_pascal'],
                'price_kind': ctx['payment_price_kind'],
                'price_field': ctx['payment_price_field'],
                'price_fk_field': ctx['payment_price_fk_field'],
                'price_relation': ctx['payment_price_relation'],
                # delete{Entity}(actorId, ids) when audited, else (ids).
                'is_audited': bool(ctx.get('is_audited')),
            })
        if ctx.get('is_self_only') and ctx.get('self_only_admin_bypass'):
            self_only_admin_bypass_entities.append(parent)
        dashboard_access_scopes[parent] = {
            'should_filter_by_org': bool(ctx.get('should_filter_by_org')),
            'org_relationship_optional': bool(ctx.get('org_relationship_optional')),
            'has_assignee_id': bool(ctx.get('has_assignee_id')),
            'is_self_only': bool(ctx.get('is_self_only')),
            'self_only_admin_bypass': bool(ctx.get('self_only_admin_bypass')),
            'filter_values': dict(ctx.get('filter_values') or {}),
        }
        dashboard_filter_specs[parent] = dashboard_filter_spec(ctx)
        # State-transition entries: gated on can_update the same way
        # service.ts.jinja2/service_validation.ts.jinja2 gate their own
        # transition-check codegen -- a governed field on a can_update=false
        # entity has no update{{Parent}}() to check it from, so there is
        # nothing for lib/state_transitions.ts to guard for this model.
        if ctx.get('state_machine_transitions') and ctx.get('can_update'):
            state_transition_entries.extend(
                {**t, 'model': model} for t in ctx['state_machine_transitions']
            )

        # --- docs/{parent}.md + app/[locale]/docs/{parent}/page.mdx ---
        doc_ctx = build_doc_entity_context(ctx)
        md_content = _render(env, 'doc_entity.md.jinja2', doc_ctx)
        _write(doc_dir / f'{parent}.md', md_content)
        _write(
            out / 'app' / '[locale]' / 'docs' / parent / 'page.mdx',
            convert_md_to_mdx(md_content, link_prefix=''),
        )
        entity_doc_summaries.append({
            'parent':     doc_ctx['parent'],
            'title':      doc_ctx['title'],
            'operations': doc_ctx['operations'],
            'can_api':    doc_ctx['can_api'],
            'has_chart':  doc_ctx['has_chart'],
        })
        openapi_entity_specs.append(build_entity_openapi(ctx))

        # --- getters.ts ---
        getters_ctx = {**ctx, 'named_constants': named_constants}
        detail_takes_user_id[parent] = bool(ctx.get('should_filter_by_org') or ctx.get('is_self_only'))
        parent_pascal_by_parent[parent] = ctx['parent_pascal']
        # A proxy view over another model (model != parent) shares that model's rows and relations:
        # the base entity is the owner.
        for _dar in (ctx.get('direct_attachment_rels') or []) if parent == model else []:
            direct_attachment_owners.append({
                'name': parent,
                'model': model,
                'pascal': ctx['parent_pascal'],
                'fk_prop': _dar['prop_name'],
                'back_relation': f"{parent}_{_dar['relation_name']}",
                'user_arg': detail_takes_user_id[parent],
            })
        _write(lib_dir / 'getters.ts', _render(env, 'getters.ts.jinja2', getters_ctx))
        _write(lib_dir / 'getters_internal.ts', _render(env, 'getters_internal.ts.jinja2', getters_ctx))

        # --- autocomplete/list custom filter stubs (cmd_377/379 DP-1) ---
        # search{Target}Options()/get{Target}Page() in getters.ts (just written
        # above) always call these — one write-once stub per entity, alongside
        # getters.ts, following the same _write_stub() skip-if-exists convention
        # as service_after_create.ts / ledger_write.ts. Default (unedited) stubs
        # return {} — a documented zero-impact no-op (see getters.ts.jinja2).
        parent_pascal = to_pascal_case(parent)
        _write_stub(
            lib_dir / 'autocomplete_filter.ts',
            _render(env, 'autocomplete_filter_stub.ts.jinja2', {
                'parent': parent,
                'parent_pascal': parent_pascal,
            }),
        )
        _write_stub(
            lib_dir / 'list_filter.ts',
            _render(env, 'list_filter_stub.ts.jinja2', {
                'parent': parent,
                'parent_pascal': parent_pascal,
            }),
        )
        # An allOf proxy entity (model != parent, e.g. 'setting' -> 'user')
        # has no Prisma model of its own -- service_validation.ts.jinja2
        # imports validateCustomRules from '@/lib/{{ model }}/...', never
        # from the proxy's own lib dir, so a stub written here would never
        # be imported by anything.
        if model == parent:
            _write_stub(
                lib_dir / 'service_validation_custom.ts',
                _render(env, 'service_validation_custom_stub.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                }),
            )

        # --- post-create side-effect hook write-once stub (cmd_923a) ---
        #
        # Same model == parent guard as service_validation_custom.ts above,
        # for the same reason: an allOf proxy view (model != parent) has no
        # Prisma model of its own, and service.ts.jinja2 imports afterCreate
        # from '@/lib/{{ model }}/...', never from the proxy's own lib dir --
        # a stub written at the proxy's lib_dir would never be imported.
        #
        # Unconditional on can_new here (unlike the call site in
        # service.ts.jinja2, which IS gated on can_create) -- deliberately
        # mirrors service_validation_custom.ts's own unconditional write
        # just above. A proxy view sharing this model can independently
        # declare x-generate.new: true even when the canonical (model ==
        # parent) entity itself has create disabled; that proxy's
        # add{{ parent_pascal }}() imports this same file via the absolute
        # '@/lib/{{ model }}/...' path (see generators.py utility_code), so
        # the stub must exist regardless of the canonical entity's own
        # can_new value.
        if model == parent:
            _write_stub(
                lib_dir / 'service_after_create.ts',
                _render(env, 'service_after_create_stub.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                }),
            )

        # --- post-update/post-delete/pre-delete/post-submit write-once
        # stubs (cmd_923b) ---
        #
        # Same model == parent guard, and the same "unconditional on this
        # view's own can_edit/can_delete" reasoning, as service_after_create.ts
        # above -- a proxy view sharing this model can independently enable
        # edit/delete/submit even when the canonical entity itself has that
        # operation disabled, and its generated service.ts imports these
        # stubs via the absolute '@/lib/{{ model }}/...' path regardless.
        if model == parent:
            _write_stub(
                lib_dir / 'service_after_update.ts',
                _render(env, 'service_after_update_stub.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                }),
            )
            _write_stub(
                lib_dir / 'service_after_delete.ts',
                _render(env, 'service_after_delete_stub.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                }),
            )
            _write_stub(
                lib_dir / 'service_validation_delete.ts',
                _render(env, 'service_validation_delete_stub.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                }),
            )
            # cmd_941 gate (1): record this entity's create/update/delete
            # stub paths so the end-of-run asymmetry check can compare them.
            _stub_asymmetry_entries.append({
                'parent': parent,
                'create_path': lib_dir / 'service_after_create.ts',
                'update_path': lib_dir / 'service_after_update.ts',
                'delete_path': lib_dir / 'service_after_delete.ts',
                'can_edit': can_edit,
                'can_delete': can_delete,
            })
            _write_stub(
                lib_dir / 'service_after_submit.ts',
                _render(env, 'service_after_submit_stub.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                }),
            )

        # --- virtual column resolver stub (per-entity, async/bulk) ---
        if ctx.get('virtual_columns'):
            vr_path = lib_dir / 'virtual_resolvers.ts'
            created = _write_stub(
                vr_path,
                _render(env, 'virtual_resolver.ts.jinja2', {
                    'parent': parent,
                    'parent_pascal': parent_pascal,
                    'virtual_columns': ctx['virtual_columns'],
                }),
            )
            if created:
                vcs = ', '.join(vc['field_name'] for vc in ctx['virtual_columns'])
                _note_stub_created(
                    vr_path,
                    f'Entity "{parent}" has virtual column(s) [{vcs}] with no resolver.',
                    'Implement resolveVirtualColumns() (the blank stub returns empty '
                    'values) and commit the file to your project SoT so it survives '
                    'cleanup and a fresh rebuild.',
                )

        # --- service.ts + service_validation stub ---
        #
        # cmd_856 [変更4 corollary]: a reservation lines-child (new/edit/
        # delete all false -- e.g. purchase_per_item, whose only value-
        # mutation path is the PARENT's own nested create/update) can still
        # declare its own x-approval.submit_on + approvable bridge and need
        # a standalone submit_for_approval action -- see
        # service_context()'s has_approvable_bridge-and-not-can_create
        # branch. needs_submit_action mirrors that same predicate here so
        # svc_ctx gets computed (and submit_actions.ts written) even though
        # service.ts itself (gated on can_new/edit/delete, unchanged below)
        # would otherwise never be reached at all for such an entity.
        needs_submit_action = (
            any(r.get('target') == 'approvable' for r in ctx.get('one_to_one_rels', []))
            and resolve_approval_submit_on(_raw_def(model, schema))[0] is not None
        )
        if can_new or can_edit or can_delete or needs_submit_action:
            svc_ctx = {**ctx, **service_context(ctx, schema)}
            if can_new or can_edit or can_delete:
                _write(lib_dir / 'service.ts', _render(env, 'service.ts.jinja2', svc_ctx))
                # Permission-checked write entry points for hand-written code (Issue #1257).
                _write(lib_dir / 'checked.ts', _render(env, 'checked_service.ts.jinja2', svc_ctx))
                if can_new or can_edit:
                    val_ctx = {**ctx, **build_validation_context(ctx)}
                    _write(lib_dir / 'service_validation.ts', _render(env, 'service_validation.ts.jinja2', val_ctx))
            # --- submit_actions.ts (cmd_841 ruling_4) ---
            #
            # Emitted for entities that declare x-approval.submit_on with an
            # approvable bridge and either can_create (the ordinary case) or
            # needs_submit_action (a reservation lines-child with neither
            # add{Parent} nor update{Parent} of its own, cmd_856 change 4)
            # -- see service_context()'s submit_for_approval_action_code.
            if svc_ctx.get('submit_for_approval_action_code'):
                _write(lib_dir / 'submit_actions.ts', _render(env, 'submit_for_approval.ts.jinja2', svc_ctx))
                print(f'  Submit-for-approval action → lib/{parent}/submit_actions.ts')

            # --- edit_guard.ts / delete_guard.ts (cmd_846(c)) ---
            #
            # assertEditAllowed/assertDeleteAllowed, called from inside
            # update{Parent}/delete{Parent} in service.ts.jinja2 itself --
            # the one choke point both the REST PUT/DELETE route
            # (api_detail_route.ts.jinja2) and the upsert{Parent}/
            # remove{Parent} Server Action (actions.ts.jinja2) already
            # funnel through. Always regenerated (pure derivation from
            # schema, not a hand-customization point) -- never a
            # _write_stub(). Gated on has_edit_guard/has_delete_guard
            # (approval_lockdown_context(), view-scoped per has_approvable_
            # bridge) so a proxy view sharing the model never gets one.
            if svc_ctx.get('has_edit_guard'):
                _write(lib_dir / 'edit_guard.ts', _render(env, 'edit_guard.ts.jinja2', svc_ctx))
            if svc_ctx.get('has_delete_guard'):
                _write(lib_dir / 'delete_guard.ts', _render(env, 'delete_guard.ts.jinja2', svc_ctx))

        # --- invalidate handler write-once stub (cmd_583) ---
        # x-generate.invalidate enabled without a configured handler/module:
        # both actions.ts.jinja2 and invalidate_action_route.ts.jinja2 import
        # invalidate{{ parent_pascal }} from lib/{{ parent }}/invalidate_handler
        # in that case — write it so the import target actually exists.
        if can_invalidate and not invalidate_module:
            inv_stub_path = lib_dir / 'invalidate_handler.ts'
            # cmd_587: only the default `{ invalidated_at: new Date() }` update is
            # safe to emit when the Prisma model actually has that column -- read
            # the real column set (not an assumption) so entities without it fall
            # back to the #290-style throw instead of a build-breaking prisma call.
            _model_fields = _prisma_models[model].fields if model in _prisma_models else {}
            inv_stub_ctx = {**ctx, 'has_invalidated_at_column': 'invalidated_at' in _model_fields}
            _write_stub(inv_stub_path, _render(env, 'invalidate_handler_stub.ts.jinja2', inv_stub_ctx))
            _note_stub_created(
                inv_stub_path,
                f'Entity "{parent}" has x-generate.invalidate enabled with no handler/module.',
                ('Review the default `invalidated_at` update written here, or '
                 if inv_stub_ctx['has_invalidated_at_column'] else
                 'Implement domain-specific invalidate logic here (the stub throws) -- '
                 'this model has no `invalidated_at` column, so no default was written -- or ')
                + 'configure x-generate.invalidate.module/handler to point elsewhere.',
            )

        # --- invalidate_guard.ts (cmd_846(c)) ---
        #
        # assertInvalidateAllowed, called from BOTH
        # invalidate_action_route.ts.jinja2 (REST) and actions.ts.jinja2's
        # invalidate{Parent} (Server Action) -- unlike edit/delete there is
        # no single service.ts choke point here (both call the same
        # generated lib/{parent}/invalidate_handler.ts directly, not
        # through service.ts), so the call is wired into both entry
        # points. Mirrors the existing assertApprovalOrder precedent
        # (both entry points call the same function -- see
        # docs/knowledge/appendix/approval-flow.md §16.6.1). Written
        # regardless of whether a custom handler/module is configured --
        # the lockdown applies independent of what the invalidate handler
        # itself does.
        if can_invalidate and ctx.get('has_invalidate_guard'):
            _write(lib_dir / 'invalidate_guard.ts', _render(env, 'invalidate_guard.ts.jinja2', ctx))

        # --- actions.ts ---
        if can_new or can_edit or can_delete or can_invalidate:
            act_ctx = {**ctx, **actions_context(ctx)}
            # uses_prisma: whether anything in this entity's rendered body
            # (not just the static template branches) calls `prisma.` — the
            # can_delete/has_commentable blocks in actions.ts.jinja2 are the
            # common case, but per-entity injected content like upsert_body
            # can also embed a raw prisma call (e.g. setting/user's
            # ownership lookup), which a static condition can't see ahead of
            # time. Render once with the import forced on to inspect the
            # actual body, then render for real with the measured flag —
            # avoids a dangling unused `import prisma` (lint finding)
            # without having to enumerate every body-content code path.
            _probe = _render(env, 'actions.ts.jinja2', {**act_ctx, 'uses_prisma': True})
            _probe_sans_import = _probe.replace("import prisma from '@/lib/prisma';\n", '', 1)
            act_ctx['uses_prisma'] = 'prisma.' in _probe_sans_import
            _write(lib_dir / 'actions.ts', _render(env, 'actions.ts.jinja2', act_ctx))

        # --- API routes ---
        if can_api:
            api_dir = out / 'app' / 'api' / parent
            if can_list or can_new:
                _write(api_dir / 'route.ts', _render(env, 'api_route.ts.jinja2', ctx))
            if can_view or can_edit or can_delete:
                _write(api_dir / '[id]' / 'route.ts', _render(env, 'api_detail_route.ts.jinja2', ctx))
            # --- capabilities route (row-level "what can I do to this
            # row right now", AI-agent-integration design doc Stage 1
            # scope item (b)) --- gated on can_view alone: it answers a
            # read-time question and reuses get{Parent}Detail (the same
            # org-scoped/self-only-scoped getter the GET detail handler
            # above already calls) as its own fetch, so it needs nothing
            # can_edit/can_delete wouldn't already gate inside the
            # response body itself.
            if can_view:
                _write(api_dir / '[id]' / 'capabilities' / 'route.ts',
                       _render(env, 'api_capabilities_route.ts.jinja2', ctx))
            if can_new or can_edit or can_delete:
                _write(api_dir / 'bulk' / 'route.ts', _render(env, 'api_bulk_route.ts.jinja2', ctx))
            # --- options route: REST side of the FK / relation autocomplete ---
            # Every entity with a REST surface can be the target of a relation,
            # and its getters.ts always carries search{Parent}Options.
            _write(api_dir / 'options' / 'route.ts', _render(env, 'api_options_route.ts.jinja2', ctx))
            # --- comment write routes: REST side of the comment box ---
            # Gated like the add/update/delete{Parent}Comment Server Actions they run
            # (emitted into actions.ts) and on the detail getter they read the record with.
            if (ctx.get('comment_actions_code') and can_view
                    and (can_new or can_edit or can_delete or can_invalidate)):
                _comment_children = ctx.get('comment_children') or []
                _comment_ctx = {
                    **ctx,
                    'comment_model': 'comment' if ctx.get('has_commentable') else _comment_children[0]['name'],
                    'comment_parent_fk': 'commentable_id' if ctx.get('has_commentable') else f"{ctx['model']}_id",
                }
                _write(api_dir / '[id]' / 'comments' / 'route.ts',
                       _render(env, 'api_comments_route.ts.jinja2', _comment_ctx))
                _write(api_dir / '[id]' / 'comments' / '[commentId]' / 'route.ts',
                       _render(env, 'api_comment_item_route.ts.jinja2', _comment_ctx))
                print(f'  Comment routes → app/api/{parent}/[id]/comments/')
            # --- attachments route: REST side of the attachment panel ---
            # Runs setAttachmentsForBridge (lib/attachment/bridge_actions.ts), the Server Action the
            # AttachmentSection panel calls, for an owner that has the panel and an edit screen.
            if attachable_bridge_ready(ctx) and can_view and can_edit:
                _write(api_dir / '[id]' / 'attachments' / 'route.ts',
                       _render(env, 'api_attachments_route.ts.jinja2', {
                           **ctx,
                           'type_ts': attachment_type_ts(schema),
                           'type_values': attachment_type_values(schema),
                       }))
                print(f'  Attachments route → app/api/{parent}/[id]/attachments/')
            print(f'  API routes → app/api/{parent}/')

            # --- CSV Export route (Phase 1: can_api+can_list+can_export) ---
            if can_list and can_export:                    # cmd_330
                _write(api_dir / 'export' / 'route.ts',
                       _render(env, 'api_export_route.ts.jinja2', ctx))
                print(f'  CSV Export route → app/api/{parent}/export/')

            # --- CSV Import route (Phase 2: entities with x-import-key + new/edit) ---
            if ctx.get('import_eligible'):
                _write(api_dir / 'import' / 'route.ts',
                       _render(env, 'api_import_route.ts.jinja2', ctx))
                print(f'  CSV Import route → app/api/{parent}/import/')
                # --- ImportModal UI component (batch4) ---
                _write(components_dir / 'ImportModal.tsx',
                       _render(env, 'components/ImportModal.tsx.jinja2', ctx))
                print(f'  ImportModal → components/{parent}/ImportModal.tsx')

        security_entity_flags[parent] = {
            'can_api': bool(can_api), 'can_list': bool(can_list), 'can_view': bool(can_view),
            'can_new': bool(can_new), 'can_edit': bool(can_edit), 'can_delete': bool(can_delete),
            'can_export': bool(can_export), 'can_invalidate': bool(can_invalidate),
            'import_eligible': bool(ctx.get('import_eligible')),
            'should_filter_by_org': bool(ctx.get('should_filter_by_org')),
            **_security_fk_shape_flags(parent, entity, schema, bool(ctx.get('should_filter_by_org')),
                                       ctx.get('set_fk_checks')),
        }

        # --- Invalidate action route (independent of can_api) ---
        if can_invalidate:
            inv_api_dir = out / 'app' / 'api' / parent / '[id]' / 'actions' / 'invalidate'
            _write(inv_api_dir / 'route.ts',
                   _render(env, 'invalidate_action_route.ts.jinja2', ctx))
            print(f'  Invalidate route → app/api/{parent}/[id]/actions/invalidate/')

        # --- column_def.tsx ---
        # Use the filtered non_comment_ch (embedded_ch), not the raw entity
        # children list — an entity whose only children are comment-type or
        # otherwise filtered out has nothing for column_def_context() to loop
        # over, leaving the unconditional GridColDef/useTranslations imports
        # unused in the written file (lint finding).
        has_children = bool(ctx['non_comment_ch'])
        if has_children and (can_view or can_edit):
            col_ctx = {**ctx, **column_def_context(ctx, schema)}
            _write(components_dir / 'column_def.tsx', _render(env, 'column_def.tsx.jinja2', col_ctx))

        # --- FormUpsert.tsx + form_validation stub ---
        if can_new or can_edit:
            ups_ctx = {**ctx, **form_upsert_context(ctx, schema)}
            _write(components_dir / 'FormUpsert.tsx', _render(env, 'form_upsert.tsx.jinja2', ups_ctx))
            # Framework-neutral state / submit orchestration FormUpsert calls
            # (and any other client rendering this form can call too).
            _write(lib_dir / 'use_entity_form.ts', _render(env, 'use_entity_form.ts.jinja2', ups_ctx))
            val_ctx = {**ctx, **build_validation_context(ctx)}
            _write(components_dir / 'form_validation.ts', _render(env, 'form_validation.ts.jinja2', val_ctx))

        # --- x-create-inline target: dialog + the server actions behind it ---
        # Only for an entity some many-to-one field offers to create in place. The
        # dialog needs the entity's own create form (can_new) and an update-free save
        # path; validate.py has already rejected targets that cannot be created this way.
        if ctx.get('is_inline_create_target') and can_new:
            _write(lib_dir / 'inline_create.ts', _render(env, 'inline_create_actions.ts.jinja2', ctx))
            _write(components_dir / 'InlineCreateDialog.tsx', _render(env, 'inline_create_dialog.tsx.jinja2', ctx))

        # --- use_entity_capabilities.ts (shared by FormUpsert and FormView) ---
        if can_new or can_edit or can_view:
            _write(lib_dir / 'use_entity_capabilities.ts', _render(env, 'use_entity_capabilities.ts.jinja2', ctx))

        # --- FormView.tsx ---
        if can_view:
            fv_ctx = {**ctx, **form_view_context(ctx, schema)}
            _write(components_dir / 'FormView.tsx', _render(env, 'form_view.tsx.jinja2', fv_ctx))
            _vo_view = version_of_for(entity['definition_key'], schema)
            if _vo_view:
                # x-version-of: the identity's version list/diff, rendered with this
                # version entity's own detail markup (see version_fields.tsx.jinja2).
                _vo_jsx = '\n'.join(i['jsx'] for i in fv_ctx['ordered_field_jsx'])
                _vo_dir = out / 'components' / _vo_view['identity']
                _vo_fields_ctx = {
                    'parent': parent, 'parent_pascal': ctx['parent_pascal'],
                    'ordered_field_jsx': fv_ctx['ordered_field_jsx'],
                    'field_names': [i['field'] for i in fv_ctx['ordered_field_jsx']],
                    'enum_ns_hooks': fv_ctx['view_enum_ns_hooks'],
                    'enum_opt_setups': fv_ctx['view_enum_opt_setups'],
                    'uses_tf': 'tf(' in _vo_jsx or 'tf(' in fv_ctx['view_enum_opt_setups'],
                    'uses_te': 'te(' in _vo_jsx or 'te(' in fv_ctx['view_enum_opt_setups'],
                    'use_dayjs': 'dayjs' in _vo_jsx,
                    'uses_format_label_value': 'formatLabelValue' in _vo_jsx,
                    'uses_decimal_format': 'formatDecimalDisplay' in _vo_jsx,
                    'needs_datetime_wrapper': '<DateTimeWrapper' in _vo_jsx,
                    'needs_image_display': '<ImageDisplay' in _vo_jsx,
                    'needs_link_display': '<AppFieldExternalLink' in _vo_jsx,
                    'needs_single_attachment_display': '<SingleAttachmentDisplay' in _vo_jsx,
                    'ui_imports': [c for c in ('AppFieldText', 'AppFieldBoolean', 'AppFieldRelation') if f'<{c}' in _vo_jsx],
                }
                _vo_fields_ctx['uses_t'] = _vo_fields_ctx['uses_tf'] or _vo_fields_ctx['uses_te'] or 'useTranslations' in (
                    fv_ctx['view_enum_ns_hooks'] + fv_ctx['view_enum_opt_setups'])
                _write(_vo_dir / 'VersionFields.tsx', _render(env, 'version_fields.tsx.jinja2', _vo_fields_ctx))
                _vo_children = [
                    {**c, 'title_key': to_camel_case(c['property_name'])}
                    for c in version_diff_children(entity['definition_key'], schema, ctx['children_raw'])
                ]
                _write(_vo_dir / 'VersionHistory.tsx', _render(env, 'version_history.tsx.jinja2', {
                    'parent': parent, 'parent_pascal': ctx['parent_pascal'],
                    'identity': _vo_view['identity'], 'number': _vo_view['number'], 'children': _vo_children,
                }))
                print(f"  VersionHistory → components/{_vo_view['identity']}/")
            if fv_ctx.get('has_approval_section'):
                _write(lib_dir / 'use_entity_approval_actions.ts',
                       _render(env, 'use_entity_approval_actions.ts.jinja2', fv_ctx))

        # --- native mobile screens (Expo): plain CRUD plus relation pickers ---
        # Rendered after the loop: a "Create new" control needs the target's own spec.
        mobile_spec = (
            build_mobile_entity_spec(ctx, build_validation_context(ctx), to_title_case, api_entities)
            if mobile_enabled else None
        )
        if mobile_spec:
            mobile_specs.append(mobile_spec)
            mobile_ctxs[parent] = ctx
        elif mobile_enabled:
            mobile_ineligible.append((parent, mobile_ineligible_reason(ctx, api_entities)))

        # --- <Child>BridgeGrid.tsx (parent-embedded DataGrid, cmd_167 §4) ---
        # Emitted for bridge children (entities with new-form x-bridge); the
        # component is embedded on each parent's FormView (see form_view_context).
        _self_bridge = get_new_form_bridge(_raw_def(model, schema))
        if _self_bridge:
            _bg_cols = (_raw_def(model, schema).get('x-display') or {}).get('table') or []
            _model_props = _raw_def(model, schema).get('properties', {}) or {}
            _df_entries = []
            for _col in _bg_cols:
                for _fname, _fcfg in _col.items():
                    _w = (_fcfg or {}).get('width')
                    _prop_def = _model_props.get(_fname, {})
                    _enum_vals = _prop_def.get('enum') if isinstance(_prop_def.get('enum'), list) and _prop_def.get('type') in ('integer', 'number') else None
                    if _enum_vals:
                        _enum_map = ', '.join(f"{i}: tf('{_fname}_{v}')" for i, v in enumerate(_enum_vals))
                        _df_entries.append(
                            "{ field: '%s', headerName: tf('%s')%s, enumLabels: { %s } }"
                            % (_fname, _fname, f', width: {_w}' if _w else '', _enum_map)
                        )
                    else:
                        from build_context import get_uri_kind
                        _uri_kind_attr = ", uriKind: 'link'" if get_uri_kind(_prop_def) == 'link' else ''
                        _df_entries.append(
                            "{ field: '%s', headerName: tf('%s')%s%s }"
                            % (_fname, _fname, f', width: {_w}' if _w else '', _uri_kind_attr)
                        )
            if not _df_entries:
                _df_entries = ["{ field: 'id', headerName: 'id' }"]
            # The child's own declared primary column (if any) is the link column;
            # a child that declares none gets no link column (no implicit 'name').
            _bg_primary = next(
                (_fname for _col in _bg_cols for _fname, _fcfg in _col.items()
                 if (_fcfg or {}).get('primary')),
                '',
            )
            _write(
                components_dir / f'{parent_pascal}BridgeGrid.tsx',
                _render(env, 'bridge_grid.tsx.jinja2', {
                    'child': parent,
                    'child_pascal': parent_pascal,
                    'bridge_fk': f"{_self_bridge['name']}_id",
                    'display_fields': ', '.join(_df_entries),
                    'primary_field': _bg_primary,
                }),
            )

        # --- Determine which pages to generate (x-display) ---
        xdisplay        = ctx.get('xdisplay')
        xdisplay_table  = ctx.get('xdisplay_table')
        has_chart       = ctx.get('has_chart', False)

        # showTable: true when no x-display at all, or x-display.table is set
        show_table = (not xdisplay) or (xdisplay_table is not None)

        # --- page list ---
        if can_list and show_table:
            pl_ctx = {**ctx, **page_list_context(ctx, schema)}
            _write(app_dir / 'page.tsx', _render(env, 'page_list.tsx.jinja2', pl_ctx))

        # --- chart pages ---
        if has_chart:
            ch_ctx = {**ctx, **chart_context(ctx, schema)}
            _write(lib_dir / 'chart-getters.ts', _render(env, 'chart_getters.ts.jinja2', ch_ctx))
            _write(app_dir / 'chart' / 'page.tsx', _render(env, 'page_chart.tsx.jinja2', ch_ctx))
            print(f'  Chart → app/[locale]/{parent}/chart/')

        # --- page new ---
        # AP-2=A: creation is parent-context only. Bridge children set new:false to
        # suppress the *standalone* create path, but still need a new page driven by
        # parent context from the URL (?parentType=&parentId=) supplied by the
        # parent-embedded grid (cmd_167 §4); the form binds the parent implicitly
        # and never shows a parent picker.
        if can_new or ctx.get('bridge_child_ir'):
            _write(app_dir / 'new' / 'page.tsx', _render(
                env, 'page_new.tsx.jinja2', {**ctx, 'version_of_new': version_of_for(parent, schema)},
            ))

        # --- page edit ---
        if can_edit:
            _write(app_dir / 'edit' / '[id]' / 'page.tsx', _render(env, 'page_edit.tsx.jinja2', ctx))

        # --- page view ---
        if can_view:
            _write(app_dir / 'view' / '[id]' / 'page.tsx', _render(env, 'page_view.tsx.jinja2', ctx))

    # --- x-splittable: split action route + UI per entity (cmd_296) ---
    #
    # Entities marked x-splittable get a POST /actions/split route that closes
    # out the parent (status=split, approvable invalidated — FS-2) and creates
    # child records inheriting the parent's fields. The split quantity field,
    # the self-referential parent FK, and the split-result boolean flag are
    # declared via x-splittable (or auto-detected) rather than hardcoded, so
    # any entity can opt in by declaring x-splittable — not just receiving.
    #
    # x-splittable accepts two forms:
    #   - `true` (legacy/bool): route only, no Σ validation, no UI.
    #   - `{quantityField, perPartRequired?, parentField?, splitResultField?}`
    #     (dict): route + Σ validation + SplitActionSection.tsx UI.
    #     parentField/splitResultField are auto-detected when omitted.
    def _detect_split_parent_field(props: dict, entity_name: str) -> str | None:
        """Self-referential many-to-one FK pointing back at `entity_name`."""
        for prop_name, prop_def in props.items():
            rel = (prop_def or {}).get('x-relationship') or {}
            if rel.get('type') == 'many-to-one' and rel.get('target') == entity_name:
                return prop_name
        return None

    def _detect_split_result_field(props: dict) -> str | None:
        """Boolean property named 'is_split_result' by convention."""
        for prop_name, prop_def in props.items():
            if (prop_def or {}).get('type') == 'boolean' and prop_name == 'is_split_result':
                return prop_name
        return None

    _splittable_defs = schema.get('definitions', {})
    for _def_key, _def_val in _splittable_defs.items():
        if not _def_key.startswith('__'):
            continue
        _split_cfg = _def_val.get('x-splittable')
        if not _split_cfg:
            continue
        # x-splittable stays on the raw entity (_def_key, '__'-prefixed); every
        # downstream use — file paths, TS identifiers, template context, FK
        # target comparisons — needs the bare model name.
        _def_key = _def_key[2:]
        _split_entity_props = _def_val.get('properties', {})
        _split_status_enum = (_split_entity_props.get('status') or {}).get('enum') or []

        _splittable_dict = _split_cfg if isinstance(_split_cfg, dict) else {}
        _qty_field    = _splittable_dict.get('quantityField')
        _per_part_req = list(_splittable_dict.get('perPartRequired') or [])
        _parent_f = _splittable_dict.get('parentField') or _detect_split_parent_field(_split_entity_props, _def_key)
        _split_r_f = _splittable_dict.get('splitResultField') or _detect_split_result_field(_split_entity_props)

        # cmd_305 FIX-B: split children of an entity whose approval hook
        # reserves inventory (x-approval.on_approved.emit_hook) get their own
        # ledger-transaction bridge per child, so the existing
        # afterApprove/afterReject hooks (which guard on a non-null bridge)
        # fire correctly instead of silently no-op'ing. See
        # docs/reservation-split-approval-reject-design.md B-3.
        # cmd_312 Phase1: bridge field name config-driven via
        # x-splittable.bridgeField (default 'inventory_transactionable_id')
        # instead of a literal membership check — see
        # get_splittable_bridge_field docstring for why this reads from
        # x-splittable rather than reverse-resolving through x-reservation.
        _bridge_field = get_splittable_bridge_field(_def_val)
        _has_inventory_bridge = bool(
            _bridge_field in _split_entity_props
            and approval_key.get_or_empty(_def_val).get('on_approved', {}).get('emit_hook')
        )

        # cmd_307 FIX-β: entities whose x-ledger-source has event_type 'receive'
        # (e.g. receiving_receipt_line) add inventory on approval — they never
        # hold an existing reservation to validate/claim/release at split time.
        # Entities without x-ledger-source (or with a non-'receive' event_type,
        # e.g. purchase_per_item) keep the existing reserve/claim/release
        # semantics. Only meaningful when the entity has a bridge at all.
        _ledger_source = _def_val.get('x-ledger-source') or {}
        _split_reserves_inventory = _has_inventory_bridge and _ledger_source.get('event_type') != 'receive'

        # OD-1: domain resolution (required — no defaults — only when this
        # split entity actually has a ledger bridge to resolve).
        _ledger_domain_vars = {}
        if _has_inventory_bridge:
            _domain_key = _splittable_dict.get('ledgerDomain')
            if not _domain_key:
                raise ValueError(
                    f"x-splittable for {_def_key!r}: ledgerDomain is required when has_inventory_bridge (OD-1)"
                )
            _domain = resolve_ledger_domain(schema, _domain_key)
            _pool_fk_field = _splittable_dict.get('poolIdField')
            if not _pool_fk_field:
                raise ValueError(
                    f"x-splittable for {_def_key!r}: poolIdField is required when has_inventory_bridge (OD-1)"
                )
            _ledger_domain_vars = {
                'ledger_entity': _domain['ledger'],
                'transactionable_entity': _domain['transactionable'],
                'pool_entity': _domain['pool'],
                'bridge_fk_field': _bridge_field,
                'pool_fk_field': _pool_fk_field,
                # cmd_546: pool entity's own item/location/lot/expiration column
                # names (OD-1 domain config), replacing what were literal
                # 'product_id'/'location'/'lot_number'/'expiration_date'
                # hardcodes throughout split_action_route.ts.jinja2.
                **_ledger_stub_field_vars(_domain, schema),
            }

        # Detect the split entity's own FK to the item-master entity (used for
        # split auto-allocate queries and lot/product-mismatch validation).
        # Only meaningful when there's a pool entity to resolve the item
        # target from — no bridge means no split_item_field consumer in the
        # template either (every use is nested inside `{% if has_inventory_bridge %}`).
        _split_item_f = (
            detect_product_id_field(
                _split_entity_props,
                pool_relation_target(_domain['pool'], _domain['item_field'], schema),
            )
            if _has_inventory_bridge else None
        )
        # cmd_546/545b: fail loud instead of silently rendering `.None` in the
        # auto-allocate WHERE clause (split_action_route.ts.jinja2) — a
        # reserve-type splittable entity with an inventory bridge always
        # needs an item FK to filter candidate pool rows by; unlike the
        # receive-type lot-mismatch check (gated by `{% if split_item_field %}`,
        # safe to skip), the reserve-type auto-allocate query has no such
        # guard and silently returning inventory across all items would be a
        # correctness bug, not a degraded-but-safe feature.
        if _has_inventory_bridge and _split_reserves_inventory and not _split_item_f:
            raise ValueError(
                f"x-splittable for {_def_key!r}: no many-to-one FK on {_def_key!r} targets "
                f"{pool_relation_target(_domain['pool'], _domain['item_field'], schema)!r} "
                f"(the entity x-ledger-entities.{_domain_key!r}.itemField targets on the pool "
                f"entity {_domain['pool']!r}) — required to filter split auto-allocate "
                f"candidates by item (OD-1)"
            )

        # perPartRequired mandatory validation:
        #   receive-type entities (not split_reserves_inventory): ALL perPartRequired fields
        #     are mandatory — a part without the lot id cannot be ledger-reconciled at
        #     approval time (no auto-allocate fallback for receive-type).
        #   reserve-type entities (split_reserves_inventory=True): only schema-required
        #     fields are mandatory; others fall back to auto-allocate
        #     (purchase_per_item.inventory_id, cmd_305 FIX-B DP-B1).
        _entity_required = set(_def_val.get('required') or [])
        _per_part_req_mandatory = (
            _per_part_req
            if _has_inventory_bridge and not _split_reserves_inventory
            else [f for f in _per_part_req if f in _entity_required]
        )

        _always_exclude = {
            'id', 'status', 'approvable_id', _bridge_field,
            *([_qty_field] if _qty_field else []),
            *([_parent_f] if _parent_f else []),
            *([_split_r_f] if _split_r_f else []),
            *_per_part_req,
        }

        _split_has_approvable = 'approvable_id' in _split_entity_props
        # cmd_847 [③]: the pre-submission split guard only makes sense for
        # entities with their own draft -> submit_on lifecycle -- an
        # x-approval-lines child (e.g. purchase_per_item) gets its
        # approval_request(s) unconditionally at the PARENT's create time
        # (get_approval_lines_props/_build_approval_lines_post_create_code),
        # with no separate "submitted" transition of its own; an empty
        # approval_requests array there means no approval_flow matched its
        # entity_name, not "still draft" -- guarding split on that would
        # reject a legitimate split with zero approval configured, not an
        # unsubmitted draft (see subtask_847f's purchase_per_item_split.cy.ts
        # regression finding).
        _split_submit_on_field, _ = (
            resolve_approval_submit_on(_def_val) if _split_has_approvable else (None, None)
        )
        _split_has_submit_on = _split_submit_on_field is not None
        # cmd_296 Phase2: one approvable per part, created directly in the
        # per-part loop (no pre-create array — unlike cmd_295's x-approval-lines
        # batch).
        # cmd_439 F1 (approved Option A): split children inherit the parent's
        # existing approval_request flow IDs unconditionally — no
        # requestor-role filter. This is a different rule from
        # x-approval-lines' creator-role-filtered flow lookup, so split no
        # longer shares _build_approval_create_block_for_entity; that
        # function remains unchanged for _build_approval_lines_post_create_code.
        # cmd_479: target_id_expr references `_splitChild.id` — the split
        # route template must create the child row (capturing it as
        # `_splitChild`) BEFORE emitting this block, or the notification
        # link can never resolve (see split_action_route.ts.jinja2).
        _split_approval_create_block = (
            _build_split_approval_inherit_block(
                indent='        ',
                target_entity_name=_def_key,
                target_id_expr='_splitChild.id',
            )
            if _split_has_approvable else ''
        )

        # Same read/write scope facts the entity's own routes use (organization
        # isolation, x-self-only): the split route must not be a way around them.
        _split_scope = dashboard_access_scopes.get(_def_key)
        if _split_scope is None:
            raise ValueError(
                f"x-splittable for {_def_key!r}: no access scope was built for this entity "
                f"(it was not generated); refusing to emit an unscoped split route"
            )
        _split_access_scope = {
            'should_filter_by_org': _split_scope['should_filter_by_org'],
            'org_relationship_optional': _split_scope['org_relationship_optional'],
            'is_self_only': _split_scope['is_self_only'],
        }

        # Coarse permission for the split route, chosen once per entity from its
        # own x-generate flags with the SAME formula the grant-all-permissions
        # gate uses: update when edit is enabled, else create when new is
        # enabled, else read. A permission the schema disabled can never be
        # assigned, so requiring it would lock every caller out.
        _split_grants = _seed_entity_grant_flags(_def_key, _splittable_defs, True)
        _split_permission_op = next(
            (op for op in ('update', 'create', 'read') if _split_grants[op]), 'read'
        )

        _split_ctx = {
            'entity_name': _def_key,
            'split_permission_op': _split_permission_op,
            'pascal_name': to_pascal_case(_def_key),
            'status_split_value': next((v for v in _split_status_enum if str(v).lower() == 'split'), 'split'),
            'status_rejected_value': next((v for v in _split_status_enum if str(v).lower() == 'rejected'), 'rejected'),
            'has_approvable': _split_has_approvable,
            'has_submit_on': _split_has_submit_on,
            'approval_create_block': _split_approval_create_block,
            'has_quantity_check': bool(_qty_field),
            'quantity_field': _qty_field,
            'per_part_required': _per_part_req,
            'parent_field': _parent_f,
            'split_result_field': _split_r_f,
            'inherited_fields': [f for f in _split_entity_props if f not in _always_exclude],
            'has_inventory_bridge': _has_inventory_bridge,
            'split_reserves_inventory': _split_reserves_inventory,
            'split_item_field': _split_item_f,
            'per_part_required_mandatory': _per_part_req_mandatory,
            **_split_access_scope,
            **_ledger_domain_vars,
        }
        _split_api_dir = out / 'app' / 'api' / _def_key / '[id]' / 'actions' / 'split'
        _write(_split_api_dir / 'route.ts', _render(env, 'split_action_route.ts.jinja2', _split_ctx))
        print(f'  Split action route → app/api/{_def_key}/[id]/actions/split/')

        # UI generation: only when quantityField is declared (dict form). The
        # legacy bool form (`x-splittable: true`) keeps pre-cmd_296 API-only
        # behavior — no UI, no Σ validation.
        if _qty_field:
            _split_ui_parts = []
            _split_uses_format_label_value = False
            _split_has_relation_field = False
            # DP-B (cmd_424): give SplitActionSection's per-part autocomplete
            # pickers access to sibling scalar field values (e.g. the parent's
            # product_id, to narrow inventory_id candidates), reusing the same
            # 'x-autocomplete-context' annotation DP-5 defined for FormUpsert
            # relation fields (schema_helpers.get_parent_relationships) —
            # applied here to whichever perPartRequired FK field carries it.
            # Purely schema-structure-driven (cmd_420 convention: no entity-
            # name check), so every other split entity's generated UI is
            # byte-identical unless it declares this annotation itself.
            _split_has_context_field = False
            _section_context_fields = []
            for _f in _per_part_req:
                _f_def = _split_entity_props.get(_f, {})
                _f_rel = (_f_def or {}).get('x-relationship') or {}
                _f_target = _f_rel.get('target')
                if not _f_target:
                    # No FK relation declared for this field — plain text input.
                    _split_ui_parts.append({'field': _f, 'is_relation': False, 'context_fields': []})
                    continue
                _f_label_field = _f_rel.get('labelField', 'id')
                _f_built = build_label_expression('item', _f_label_field, _f_target, schema)
                if _f_built['has_format']:
                    _split_uses_format_label_value = True
                _split_has_relation_field = True
                _f_ctx_fields = list(_f_def.get('x-autocomplete-context') or [])
                if _f_ctx_fields:
                    _split_has_context_field = True
                    for _cf in _f_ctx_fields:
                        if _cf not in _section_context_fields:
                            _section_context_fields.append(_cf)
                _split_ui_parts.append({
                    'field': _f,
                    'is_relation': True,
                    'target': _f_target,
                    'target_pascal': to_pascal_case(_f_target),
                    'label_expr': _f_built['expression'],
                    'context_fields': _f_ctx_fields,
                })
            _split_ui_ctx = {
                'entity_name': _def_key,
                'pascal_name': to_pascal_case(_def_key),
                'quantity_field': _qty_field,
                'per_part_required': _split_ui_parts,
                'split_uses_format_label_value': _split_uses_format_label_value,
                'split_has_relation_field': _split_has_relation_field,
                'split_has_context_field': _split_has_context_field,
                'section_context_fields': _section_context_fields,
            }
            _split_ui_dir = out / 'components' / _def_key
            _write(_split_ui_dir / 'SplitActionSection.tsx', _render(env, 'split_action_section.tsx.jinja2', _split_ui_ctx))
            print(f'  SplitActionSection.tsx → components/{_def_key}/')

    # --- Dashboard catalog (lib/dashboard/catalog.ts) ---
    dashboard_catalog = build_dashboard_catalog(schema, dashboard_filter_specs)
    if True:
        _write(
            out / 'lib' / 'dashboard' / 'catalog.ts',
            _render(env, 'dashboard_catalog.ts.jinja2', {'entities': dashboard_catalog}),
        )
        print(f'  Dashboard catalog → lib/dashboard/catalog.ts ({len(dashboard_catalog)} entities)')
        _write(
            out / 'lib' / 'dashboard' / 'access-scope.ts',
            _render(env, 'dashboard_access_scope.ts.jinja2', {'scopes': dashboard_access_scopes}),
        )
        print(f'  Dashboard access scope → lib/dashboard/access-scope.ts ({len(dashboard_access_scopes)} entities)')

    # --- Dashboard aggregate REST endpoint (app/api/dashboard/aggregate/route.ts) ---
    # Emitted when at least one dashboardable entity exists so the endpoint
    # has entities to query. The route uses API-key auth + requireApiPermission.
    if dashboard_catalog:
        _write(
            out / 'app' / 'api' / 'dashboard' / 'aggregate' / 'route.ts',
            _render(env, 'dashboard_aggregate_route.ts.jinja2', {}),
        )
        print('  Dashboard aggregate route → app/api/dashboard/aggregate/route.ts')

    # --- Attachment bridge actions (lib/attachment/bridge_actions.ts) ---
    #
    # Always emitted (subtask_769d): components/_standard/AttachmentSection.tsx
    # unconditionally imports `setAttachmentsForBridge` from this module
    # regardless of schema, so the file must exist even with zero owners.
    # Lives at a path distinct from `lib/attachment/actions.ts` (the
    # standard per-entity CRUD actions file) so the two never collide when
    # `attachment` is *also* independently generated (x-generate on the
    # `attachment` entity itself, needed for the OTO-selector "otsu" FK
    # pattern) -- prior to this rename both writers targeted
    # `lib/attachment/actions.ts`, and whichever ran later silently clobbered
    # the other's exports (see subtask_769d report for the reproduction).
    attachable_owners = build_attachable_owners(schema)
    _bridge_read_owners = [
        {'name': o['name'], 'pascal': parent_pascal_by_parent[o['name']], 'user_arg': detail_takes_user_id[o['name']]}
        for o in attachable_owners if o['name'] in parent_pascal_by_parent
    ]
    # Read authorization and the "unlinked" definition for attachments, and the one route that
    # delivers stored files (the only way to read an object).
    _write(
        out / 'lib' / 'attachment' / 'access.ts',
        _render(env, 'attachment_access.ts.jinja2', {
            'bridge_owners': _bridge_read_owners,
            'direct_owners': direct_attachment_owners,
            # Each owner entity's detail getter is imported once, however many of its fields point at attachments.
            'getter_owners': sorted(
                {o['name']: o for o in [*_bridge_read_owners, *direct_attachment_owners]}.values(),
                key=lambda o: o['name'],
            ),
        }),
    )
    print(f'  Attachment access → lib/attachment/access.ts ({len(_bridge_read_owners)} bridge owners, '
          f'{len(direct_attachment_owners)} direct-FK fields)')
    _write(
        out / 'app' / 'api' / 'attachments' / '[id]' / 'route.ts',
        _render(env, 'attachment_serve_route.ts.jinja2', {}),
    )
    print('  Attachment serve route → app/api/attachments/[id]/route.ts')
    _write(
        out / 'lib' / 'attachment' / 'bridge_actions.ts',
        _render(env, 'attachment_actions.ts.jinja2', {
            'owners': attachable_owners,
            'type_ts': attachment_type_ts(schema),
        }),
    )
    print(f'  Attachment bridge actions → lib/attachment/bridge_actions.ts ({len(attachable_owners)} owners)')

    # --- Direct-attachment FK server action (lib/attachment/direct_actions.ts) ---
    #
    # Only emitted when at least one entity declares an
    # `x-relationship: {target: attachment, type: direct}` FK (subtask_788b, fixing
    # a cmd_788 regression). Unlike lib/attachment/bridge_actions.ts above -- which
    # components/_standard/AttachmentSection.tsx really does unconditionally import,
    # so it must always exist -- nothing in this repo's hand-written components
    # statically imports createDirectAttachment; SingleAttachmentUpload.tsx takes it
    # as an injected `createAttachment` prop specifically so it stays import-free
    # (see its own docstring), and the only static importer is the GENERATED
    # per-entity FormUpsert.tsx for an entity that actually has a direct-attachment
    # field. Emitting this file unconditionally made every consumer's `tsc` build
    # depend on `attachment.attachable_id` being nullable in their prisma/
    # schema.prisma -- the documented Prisma-alignment prerequisite for this feature
    # (docs/knowledge/schema-yaml-configuration.md "Direct Attachment FK") -- even
    # for a consumer that declares zero `type: direct` fields and so was never told
    # to apply it: proj_c/proj_g/proj_h all failed `tsc` with TS2322 on this exact
    # file despite none of them using the feature.
    if schema_has_direct_attachment_fk(schema):
        _write(
            out / 'lib' / 'attachment' / 'direct_actions.ts',
            _render(env, 'direct_attachment_actions.ts.jinja2', {
                'type_ts': attachment_type_ts(schema),
            }),
        )
        print('  Direct-attachment FK action → lib/attachment/direct_actions.ts')
        # The same function over REST, for callers that carry a mobile access token or API key.
        _write(
            out / 'app' / 'api' / 'attachment' / 'direct' / 'route.ts',
            _render(env, 'api_direct_attachment_route.ts.jinja2', {
                'type_ts': attachment_type_ts(schema),
                'type_values': attachment_type_values(schema),
            }),
        )
        print('  Direct-attachment FK REST route → app/api/attachment/direct/route.ts')

    # --- Named constants (lib/reaction_constants.ts) ---
    # named_constants was pre-computed before the entity loop
    if named_constants:
        _write(
            out / 'lib' / 'reaction_constants.ts',
            _render(env, 'reaction_constants.ts.jinja2', {'named_constants': named_constants}),
        )
        print(f'  Named constants → lib/reaction_constants.ts ({len(named_constants)} constant(s))')

    # --- Time zone enum mapping (lib/_timezone.ts) ---
    # Always written: the `Timezone` Prisma enum ships with the base schema, and the IANA spelling
    # of each member exists only in this generated map.
    _write(out / 'lib' / '_timezone.ts', _render_timezone_ts(env))
    print(f'  Time zone mapping → lib/_timezone.ts ({len(TIMEZONES)} zones)')

    # --- Self-only admin-bypass entity list (lib/self_only_admin_bypass_entities.ts) ---
    # x-self-only entities with admin_bypass:true (cmd_536) — the privileged
    # role's item-level bypass is granted by trySelfOnlyAdminBypass() inside
    # each entity's own getters, but the separate, coarser
    # requireApiPermission()/getModelPermissions() gate has no permission
    # row to check (these entities are deliberately excluded from
    # cypress/support/db-helpers.ts's ALL_ENTITIES-driven grants, and in
    # production nobody grants a permission row for a self-service entity
    # either) — without this list, that coarse gate 403s before the
    # item-level bypass ever gets a chance to run. Always written (even
    # empty) so `lib/authz.ts`'s import never dangles.
    _write(
        out / 'lib' / 'self_only_admin_bypass_entities.ts',
        _render(env, 'self_only_admin_bypass_entities.ts.jinja2', {
            'entities': self_only_admin_bypass_entities,
        }),
    )
    print(f'  Self-only admin-bypass entities → lib/self_only_admin_bypass_entities.ts ({len(self_only_admin_bypass_entities)} entities)')

    # --- State-transition gatekeeper table (lib/state_transitions.ts) ---
    # state_transition_entries was collected across every model in the
    # entity loop above -- see its declaration comment. Unlike
    # self_only_admin_bypass_entities.ts, this file's import is itself
    # conditional: service_validation.ts.jinja2 only imports
    # assertTransitionAllowed/assertInitialStateAllowed from here inside
    # `{% if state_machine_transitions and can_update %}` -- the exact same
    # condition that gates whether an entity contributes to
    # state_transition_entries above. So a schema with zero governed fields
    # produces zero entries AND zero importers, and this file can be
    # skipped entirely rather than always emitted empty -- a schema with no
    # x-state-machines usage must generate byte-identical output to before
    # this feature existed (Issue #696).
    if state_transition_entries:
        _write(
            out / 'lib' / 'state_transitions.ts',
            _render(env, 'state_transitions.ts.jinja2', {
                'entries': state_transition_entries,
            }),
        )
        print(f'  State-transition gatekeeper table → lib/state_transitions.ts ({len(state_transition_entries)} governed field(s))')
    else:
        print('  State-transition gatekeeper table → skipped (no state-transition-governed fields in this schema)')

    # --- anonymize_user.ts (lib/compliance/anonymize_user.ts) ---
    # Emitted when the user entity has at least one x-pii annotated field.
    # Generates GDPR Art.17 right-to-erasure scrub function from x-pii annotations.
    anon_ctx = build_anonymize_user_context(schema)
    anon_ctx['storage'] = 'gcs' if cloud_enabled and cloud_provider == 'gcp' else 'vercel'
    if anon_ctx['has_pii_user']:
        _write(
            out / 'lib' / 'compliance' / 'anonymize_user.ts',
            _render(env, 'anonymize_user.ts.jinja2', anon_ctx),
        )
        print(f"  anonymize_user → lib/compliance/anonymize_user.ts ({len(anon_ctx['pii_fields'])} x-pii fields)")

    # --- Mention parser (lib/mention/parser.ts) ---
    # Emitted when at least one field in any schema definition is annotated with x-mention: true.
    _has_any_mention = any(
        any(
            isinstance(prop, dict) and prop.get('x-mention') is True
            for prop in defn.get('properties', {}).values()
        )
        for defn in schema.get('definitions', {}).values()
        if isinstance(defn, dict)
    )
    if _has_any_mention:
        _write(
            out / 'lib' / 'mention' / 'parser.ts',
            _render(env, 'mention_parser.ts.jinja2', {}),
        )
        print('  Mention parser → lib/mention/parser.ts')
        _write(
            out / 'lib' / 'mention' / 'search.ts',
            _render(env, 'mention_search.ts.jinja2', {}),
        )
        print('  Mention candidate search → lib/mention/search.ts')
        _write(
            out / 'lib' / 'mention' / 'recipients.ts',
            _render(env, 'mention_recipients.ts.jinja2', {}),
        )
        print('  Mention recipient scoping → lib/mention/recipients.ts')
        _resolvers_ts = ''.join(mention_record_resolvers)
        _write(
            out / 'lib' / 'mention' / 'record_org.ts',
            _render(env, 'mention_record_org.ts.jinja2', {
                'resolvers': _resolvers_ts,
                'needs_associated_orgs': 'getAssociatedOrganizations' in _resolvers_ts,
            }),
        )
        print(f'  Mention record organization lookup → lib/mention/record_org.ts ({len(mention_record_resolvers)} entity/entities)')
        _write(
            out / 'app' / 'api' / 'mention' / 'users' / 'route.ts',
            _render(env, 'mention_users_api_route.ts.jinja2', {}),
        )
        print('  Mention candidate search route → app/api/mention/users/route.ts')

    # --- Stripe payment integration write-once stubs (cmd_706) ---
    # Emitted when at least one entity in any schema definition declares
    # x-payment: true. Same write-once convention as
    # lib/<parent>/invalidate_handler.ts (cmd_583) -- these files are
    # only written if they don't already exist, so a consumer's hand-written
    # implementation is never clobbered by regeneration.
    _has_any_payment = any(
        isinstance(defn, dict) and defn.get('x-payment') is True
        for defn in schema.get('definitions', {}).values()
    )
    if _has_any_payment:
        stripe_lib_path = out / 'lib' / 'stripe.ts'
        _write_stub(stripe_lib_path, _render(env, 'stripe_lib_stub.ts.jinja2', {}))
        print('  Stripe SDK stub → lib/stripe.ts')
        _note_stub_created(
            stripe_lib_path,
            'x-payment: true is declared on at least one entity.',
            'Set STRIPE_SECRET_KEY in your env (this stub fails closed if unset).',
        )

        # Checkout's success_url / cancel_url land on these two pages; without
        # them the buyer gets a 404 right after paying or cancelling.
        for _kind in ('success', 'cancel'):
            _return_page_path = out / 'app' / '[locale]' / 'payment' / _kind / 'page.tsx'
            _write_stub(_return_page_path, _render(env, f'stripe_payment_{_kind}_page.tsx.jinja2', {}))
            print(f'  Checkout return page → app/[locale]/payment/{_kind}/page.tsx')
            _note_stub_created(
                _return_page_path,
                'x-payment: true is declared on at least one entity.',
                f'Adjust the Payment.{_kind}* copy in messages/*.json or replace the markup.',
            )

        # --- x-payment record lifecycle (Issue #775) --- always regenerated
        # (not stubs): they depend on which entities declare x-payment.
        # lib/payment/payment_source.ts is the one place that reads an
        # entity's Price id and quantity.
        _payment_ctx = {'payment_entities': payment_entities}
        # One write-once quantity hook per x-payment entity: how many units of
        # the resolved Price one record is charged for (default 1). Hand-edited
        # for e.g. a per-night charge; never overwritten once it exists.
        for _pay_e in payment_entities:
            _qty_path = out / 'lib' / 'payment' / f"{_pay_e['entity_name']}_quantity.ts"
            _write_stub(_qty_path, _render(env, 'payment_quantity_stub.ts.jinja2', _pay_e))
            print(f"  Payment quantity hook → lib/payment/{_pay_e['entity_name']}_quantity.ts")
            _note_stub_created(
                _qty_path,
                f"x-payment: true is declared on {_pay_e['entity_name']}.",
                'Edit it if one record should be charged for more than one unit of the Price.',
            )
        for _pay_tpl, _pay_out in (
            ('payment_source.ts.jinja2', 'payment_source.ts'),
            ('payment_checkout.ts.jinja2', 'checkout.ts'),
            ('payment_stripe_client.ts.jinja2', 'stripe_client.ts'),
            ('payment_fake_stripe.ts.jinja2', 'fake_stripe.ts'),
            ('payment_webhook_dispatch.ts.jinja2', 'payment_webhook_dispatch.ts'),
            # Issue #789: what the reserved `payment_reconciliation` scheduled
            # task runs. Emitted with the rest of the lifecycle whether or not
            # the task is declared, so the module always type-checks.
            ('payment_reconcile.ts.jinja2', 'reconcile.ts'),
        ):
            _write(out / 'lib' / 'payment' / _pay_out, _render(env, _pay_tpl, _payment_ctx))
        print(f'  Payment lifecycle → lib/payment/ ({len(payment_entities)} entities)')
        inject_payable_into_schema(out / 'prisma' / 'schema.prisma')

        webhook_route_path = out / 'app' / 'api' / 'webhooks' / 'stripe' / 'route.ts'
        _write_stub(webhook_route_path, _render(env, 'stripe_webhook_route_stub.ts.jinja2', {}))
        print('  Webhook receiver stub → app/api/webhooks/stripe/route.ts')
        _note_stub_created(
            webhook_route_path,
            'x-payment: true is declared on at least one entity.',
            'Set STRIPE_WEBHOOK_SECRET (the payment lifecycle itself is handled in lib/payment/).',
        )

    # --- audit_log storage factory and jobs (x-generator.audit-log-storage.enabled) ---
    # Opt-in (default off). lib/audit-log-ops/ is the only entry point into the storage
    # adapters (lib/audit-log-integrity/storage-{gcs,s3}.ts), so an app that leaves the flag
    # off references neither adapter and neither storage SDK.
    if audit_log_storage_enabled(schema):
        for _als_tpl, _als_out in (
            ('audit_log_storage_factory.ts.jinja2', 'storage-factory.ts'),
            ('audit_log_jobs.ts.jinja2', 'jobs.ts'),
        ):
            _write(out / 'lib' / 'audit-log-ops' / _als_out, _render(env, _als_tpl, {}))
        print('  audit_log storage factory and jobs → lib/audit-log-ops/')

    # --- Comment/reaction service layer (lib/comment/service.ts, lib/reaction/service.ts) ---
    # Emitted whenever x-internal enum entities exist (i.e., reactions are
    # enabled) -- same gate as the reactions API route below, since both
    # features share the same comment/reaction models. comment/reaction have
    # no x-generate (no standalone pages/API — see docs/knowledge/
    # schema-yaml-configuration.md §"x-internal at the entity level"), so
    # they are not run through extract_entities()/the per-entity pipeline:
    # that pipeline's service.ts assumes a standard creator_id+updater_id
    # CRUD shape (see service.ts.jinja2/service_context()), but `comment`
    # has no updater_id and `reaction` has neither creator_id nor updater_id
    # plus toggle (delete-if-exists-else-create) write semantics — forcing
    # them through the generic machinery would require widening it for a
    # shape no other entity has. Written directly here instead, following
    # the same "bespoke schema-wide artifact" pattern already used below for
    # the reactions API route and above for the mention parser/search
    # modules. _build_comment_actions_bridge() (build_context.py) and
    # comment_reactions_api_route.ts.jinja2 both call these functions
    # instead of writing `prisma.comment.*`/`prisma.reaction.*` directly, so
    # check_generated.py's write:direct rule treats them the same as any
    # other entity's service.ts.
    if named_constants:
        _write(
            out / 'lib' / 'comment' / 'service.ts',
            _render(env, 'comment_service.ts.jinja2', {}),
        )
        print('  Comment service layer → lib/comment/service.ts')
        _write(
            out / 'lib' / 'reaction' / 'service.ts',
            _render(env, 'reaction_service.ts.jinja2', {
                'reaction_value_type': reaction_type_ts(schema),
            }),
        )
        print('  Reaction service layer → lib/reaction/service.ts')

    # --- Comment reactions API route (app/api/comment/[commentId]/reactions/toggle/route.ts) ---
    # Emitted whenever x-internal enum entities exist (i.e., reactions are enabled).
    # D3=A: toggle endpoint is POST /api/comment/[commentId]/reactions/toggle
    if named_constants:
        _reaction_const = next((c for c in named_constants if c['entity_name'] == 'reaction'), None)
        _write(
            out / 'app' / 'api' / 'comment' / '[commentId]' / 'reactions' / 'toggle' / 'route.ts',
            _render(env, 'comment_reactions_api_route.ts.jinja2', {
                'value_type': reaction_type_ts(schema),
                'runtime_type': _reaction_const['value_type'] if _reaction_const else 'number',
            }),
        )
        print('  Comment reactions API route → app/api/comment/[commentId]/reactions/toggle/route.ts')

    # --- Approval event dispatch (lib/approval_request/on_approved_dispatch.ts) ---
    #
    # Emitted when at least one entity declares `x-approval` at the top level.
    # Builds an `approvable_entities` list and generates the dispatch module plus
    # per-entity service_after_approve once-stubs (emit_hook: true only).
    defs = schema.get('definitions', {})
    # cmd_865: fail-closed structural validation of every entity's
    # x-approval clause combination, before any approval-related file
    # (dispatch modules, service.ts's edit guard, etc.) is generated from
    # it. One pass over every x-approval-declaring definition.
    for _val_def_key, _val_def_val in defs.items():
        if not _val_def_key.startswith('__'):
            continue
        _val_x_approval = approval_key.get(_val_def_val)
        if not _val_x_approval:
            continue
        _val_entity_name = _val_def_key[2:]
        # x-generate lives on the BARE definitions key after
        # build_user_schema.py's transform (see _entity_is_write_reachable's
        # docstring) -- fall back to the '__'-prefixed def for entities with
        # no bare counterpart.
        _val_x_generate = defs.get(_val_entity_name, {}).get('x-generate') or _val_def_val.get('x-generate') or {}
        _val_can_update = _val_x_generate.get('edit', True) is not False
        _val_is_editable = _val_can_update or _entity_is_write_reachable(_val_entity_name, defs)
        _validate_x_approval_combinations(
            _val_entity_name, _val_x_approval, _val_def_val.get('properties', {}), _val_is_editable,
        )

    # x-version-of: one lib/<version>/version_of.ts per version entity (number
    # assignment, open-draft guard), called from service.ts and
    # the approval dispatch modules below. Always regenerated, never a stub.
    for _vo in version_of_entities(schema):
        _write(
            out / 'lib' / _vo['version'] / 'version_of.ts',
            _render(env, 'version_of.ts.jinja2', _vo),
        )
        print(f"  Version helpers → lib/{_vo['version']}/version_of.ts")
        # New-version screen: the prefill the create page reads (no record is
        # created until the user saves).
        _write(
            out / 'lib' / _vo['version'] / 'version_of_prefill.ts',
            _render(env, 'version_of_prefill.ts.jinja2', {
                **_vo, 'pascal': to_pascal_case(_vo['version']),
                'detail_takes_user_id': detail_takes_user_id.get(_vo['version'], False),
                'plan': version_of_prefill_plan(_vo, schema, _prisma_models),
            }),
        )
        print(f"  New-version prefill → lib/{_vo['version']}/version_of_prefill.ts")

    approvable_entities = []
    for def_key, def_val in defs.items():
        if not def_key.startswith('__'):
            continue
        x_approval = approval_key.get(def_val)
        if not x_approval:
            continue
        on_approved = x_approval.get('on_approved', {})
        if not on_approved:
            continue
        # x-approval stays on the raw entity (def_key, '__'-prefixed); template
        # context (snake_name/pascal_name/lib path) needs the bare model name.
        def_key = def_key[2:]
        x_ledger_source = def_val.get('x-ledger-source', {})
        x_splittable = def_val.get('x-splittable', {})
        entity_props = def_val.get('properties', {})
        resolved_sf = _resolve_set_fields(entity_props, on_approved.get('set_fields') or {})
        # OD-1: domain resolution (required — no defaults — only when this
        # entity actually declares x-ledger-source).
        _ent_domain_vars = {}
        if x_ledger_source:
            _ent_domain_key = x_ledger_source.get('ledgerDomain')
            if not _ent_domain_key:
                raise ValueError(
                    f"x-ledger-source for {def_key!r}: ledgerDomain is required (OD-1)"
                )
            _ent_domain = resolve_ledger_domain(schema, _ent_domain_key)
            _ent_domain_vars = {
                'ledger_entity': _ent_domain['ledger'],
                'transactionable_entity': _ent_domain['transactionable'],
                'pool_entity': _ent_domain['pool'],
                # Entity's own per-row bridge FK — same config source as the
                # split-route bridge field (get_splittable_bridge_field), since
                # a ledger-source entity's bridge FK is declared identically.
                'bridge_fk_field': get_splittable_bridge_field(def_val),
                **_ledger_stub_field_vars(_ent_domain, schema),
            }
        elif x_splittable.get('ledgerDomain'):
            # Phase 3 / OD-3 (Option B): a splittable, approval-driven entity with
            # no x-ledger-source of its own (e.g. purchase_per_item) is the "Ship"
            # side of a ledger_transaction reservation — reserved_quantity was
            # already moved at reserve time, and approval nets outstanding
            # reserved_delta per lot before writing the ship row(s). Resolve the
            # same domain the split route uses (x-splittable.ledgerDomain) so the
            # generated skeleton names the real entities instead of a bare TODO.
            _ent_domain = resolve_ledger_domain(schema, x_splittable['ledgerDomain'])
            _ent_domain_vars = {
                'ledger_entity': _ent_domain['ledger'],
                'transactionable_entity': _ent_domain['transactionable'],
                'pool_entity': _ent_domain['pool'],
                'bridge_fk_field': get_splittable_bridge_field(def_val),
                'is_ship_skeleton': True,
                **_ledger_stub_field_vars(_ent_domain, schema),
            }
        approvable_entities.append({
            'snake_name': def_key,
            'pascal_name': to_pascal_case(def_key),
            'set_fields': resolved_sf,
            'emit_hook': bool(on_approved.get('emit_hook', False)),
            'exclusive_check': bool(set(resolved_sf) & set(_exclusive_parent_all_columns(def_key, schema))),
            'version_of': version_of_for(def_key, schema),
            'has_ledger_source': bool(x_ledger_source),
            'ledger_source': x_ledger_source,
            'is_ship_skeleton': False,
            **_ent_domain_vars,
        })
    _write(
        out / 'lib' / 'approval_request' / 'on_approved_dispatch.ts',
        _render(env, 'on_approved_dispatch.ts.jinja2', {'approvable_entities': approvable_entities}),
    )
    print(f'  Approval dispatch → lib/approval_request/on_approved_dispatch.ts ({len(approvable_entities)} entities)')

    # --- x-exclusive-parents helper (lib/<child>/exclusive_parents.ts) ---
    #
    # One helper per declared child, written whether or not the child has pages
    # of its own: the parent's nested child writes import it even for a child
    # with no x-generate. Nothing is written for a schema without the key.
    for def_key in defs:
        if def_key.startswith('__'):
            continue
        _excl_columns = _exclusive_parent_all_columns(def_key, schema)
        if _excl_columns:
            _write(
                out / 'lib' / def_key / 'exclusive_parents.ts',
                _render(env, 'exclusive_parents.ts.jinja2', {'child': def_key, 'columns': _excl_columns}),
            )

    # --- Approvable target resolver (lib/approval_request/resolve_target.ts) ---
    #
    # cmd_479: entity_name + approvable_id -> target row id, used to build
    # notification links that point at the approvable's own detail page.
    # Distinct from `approvable_entities` above: that list is gated on
    # x-approval.on_approved (post-approval side effects), but every entity
    # with an approvable bridge needs to be resolvable here regardless of
    # whether it declares on_approved, since Trigger #2/#3 notifications
    # fire independently of that config.
    # cmd_818 GROUP C: one entry per VIEW (not per raw model) — a proxy
    # view's entity_name is now the view key ('parent'), so resolution
    # here must be keyed the same way, while the actual Prisma call still
    # needs the real model. `entities` (extract_entities(), already in
    # scope) already carries one {parent, model} pair per generated view;
    # reuse it instead of iterating raw defs directly (which collapses
    # every view sharing one raw model into a single entry keyed by model
    # name — exactly the bug this fixes).
    approvable_bridge_entities = []
    for entity in entities:
        def_val = defs.get(f"__{entity['model']}", {})
        props = def_val.get('properties', {})
        has_approvable_bridge = any(
            isinstance(p, dict)
            and (p.get('x-relationship') or {}).get('type') == 'one-to-one_bridge'
            and (p.get('x-relationship') or {}).get('target') == 'approvable'
            for p in props.values()
        )
        if not has_approvable_bridge:
            continue
        approvable_bridge_entities.append({
            'parent': entity['parent'],
            'model': entity['model'],
            # Mirrors should_filter_by_org: an entity with an organization_id
            # column is organization-scoped, so approve/reject must check the
            # approver belongs to the target record's organization.
            'org_scoped': 'organization_id' in props,
        })
    # Always emitted (mirrors on_approved_dispatch.ts below) — actions.ts
    # imports this unconditionally, so it must exist even with zero entities.
    _write(
        out / 'lib' / 'approval_request' / 'resolve_target.ts',
        _render(env, 'resolve_approvable_target.ts.jinja2', {'entities': approvable_bridge_entities}),
    )
    print(f'  Approvable target resolver → lib/approval_request/resolve_target.ts ({len(approvable_bridge_entities)} entities)')

    for ent in approvable_entities:
        if ent['emit_hook']:
            if ent.get('has_ledger_source'):
                _event_type = ent.get('ledger_source', {}).get('event_type', '')
                if _event_type == 'move':
                    template_name = 'ledger_move_stub.ts.jinja2'
                elif _event_type == 'adjust':
                    template_name = 'ledger_adjust_stub.ts.jinja2'
                else:
                    template_name = 'ledger_write_stub.ts.jinja2'
            else:
                template_name = 'service_after_approve_stub.ts.jinja2'
            _write_stub(
                out / 'lib' / ent['snake_name'] / 'service_after_approve.ts',
                _render(env, template_name, ent),
            )
            print(f"  Approval stub → lib/{ent['snake_name']}/service_after_approve.ts")

    # --- Rejection event dispatch (lib/approval_request/on_rejected_dispatch.ts) ---
    #
    # Emitted when at least one entity declares `x-approval.on_rejected`.
    # Symmetric to on_approved. Builds rejectable_entities list, generates
    # dispatch module and per-entity service_after_reject once-stubs (emit_hook only).
    rejectable_entities = []
    for def_key, def_val in defs.items():
        if not def_key.startswith('__'):
            continue
        x_approval = approval_key.get(def_val)
        if not x_approval:
            continue
        on_rejected = x_approval.get('on_rejected', {})
        if not on_rejected:
            continue
        def_key = def_key[2:]
        entity_props = def_val.get('properties', {})
        resolved_sf = _resolve_set_fields(entity_props, on_rejected.get('set_fields') or {})
        rejectable_entities.append({
            'snake_name': def_key,
            'pascal_name': to_pascal_case(def_key),
            'set_fields': resolved_sf,
            'emit_hook': bool(on_rejected.get('emit_hook', False)),
            'exclusive_check': bool(set(resolved_sf) & set(_exclusive_parent_all_columns(def_key, schema))),
            'terminal': bool(on_rejected.get('terminal', False)),
            'version_of': version_of_for(def_key, schema),
        })
    # tx / approvableId are only read inside the per-entity `if (set_fields or
    # emit_hook)` body (see the template); rejectedByUserId only inside the
    # emit_hook arm. An empty or fields-less rejectable_entities list leaves
    # them dead — same interface-conformance case as on_approved_dispatch.ts,
    # since dispatchOnRejected's 4-arg signature is a stable call-site
    # contract (cmd_529).
    _rejected_body_needed = any(e['set_fields'] or e['emit_hook'] for e in rejectable_entities)
    _rejected_hook_needed = any(e['emit_hook'] for e in rejectable_entities)
    _write(
        out / 'lib' / 'approval_request' / 'on_rejected_dispatch.ts',
        _render(env, 'on_rejected_dispatch.ts.jinja2', {
            'rejectable_entities': rejectable_entities,
            'rejected_body_needed': _rejected_body_needed,
            'rejected_hook_needed': _rejected_hook_needed,
        }),
    )
    print(f'  Rejection dispatch → lib/approval_request/on_rejected_dispatch.ts ({len(rejectable_entities)} entities)')
    for ent in rejectable_entities:
        if ent['emit_hook']:
            _write_stub(
                out / 'lib' / ent['snake_name'] / 'service_after_reject.ts',
                _render(env, 'service_after_reject_stub.ts.jinja2', ent),
            )
            print(f"  Rejection stub → lib/{ent['snake_name']}/service_after_reject.ts")

    # --- Withdrawal event dispatch (lib/approval_request/on_withdrawn_dispatch.ts) ---
    #
    # cmd_841 ruling_1: symmetric to on_rejected above, minus the terminal
    # concept (a withdrawal always leaves the door open to resubmission --
    # see docs/knowledge and lib/approval_request/actions_core.ts's
    # withdrawApprovalRequest). Emitted when at least one entity declares
    # `x-approval.on_withdrawn`.
    withdrawable_entities = []
    for def_key, def_val in defs.items():
        if not def_key.startswith('__'):
            continue
        x_approval = approval_key.get(def_val)
        if not x_approval:
            continue
        on_withdrawn = x_approval.get('on_withdrawn', {})
        if not on_withdrawn:
            continue
        def_key = def_key[2:]
        entity_props = def_val.get('properties', {})
        resolved_sf = _resolve_set_fields(entity_props, on_withdrawn.get('set_fields') or {})
        withdrawable_entities.append({
            'snake_name': def_key,
            'pascal_name': to_pascal_case(def_key),
            'set_fields': resolved_sf,
            'emit_hook': bool(on_withdrawn.get('emit_hook', False)),
            'exclusive_check': bool(set(resolved_sf) & set(_exclusive_parent_all_columns(def_key, schema))),
            'version_of': version_of_for(def_key, schema),
        })
    # Always emitted (mirrors on_rejected_dispatch.ts above) — actions.ts
    # imports this unconditionally, so it must exist even with zero entities.
    _withdrawn_body_needed = any(e['set_fields'] or e['emit_hook'] for e in withdrawable_entities)
    _write(
        out / 'lib' / 'approval_request' / 'on_withdrawn_dispatch.ts',
        _render(env, 'on_withdrawn_dispatch.ts.jinja2', {
            'withdrawable_entities': withdrawable_entities,
            'withdrawn_body_needed': _withdrawn_body_needed,
        }),
    )
    print(f'  Withdrawal dispatch → lib/approval_request/on_withdrawn_dispatch.ts ({len(withdrawable_entities)} entities)')
    for ent in withdrawable_entities:
        if ent['emit_hook']:
            _write_stub(
                out / 'lib' / ent['snake_name'] / 'service_after_withdraw.ts',
                _render(env, 'service_after_withdraw_stub.ts.jinja2', ent),
            )
            print(f"  Withdrawal stub → lib/{ent['snake_name']}/service_after_withdraw.ts")

    # --- Pre-approve/pre-reject/pre-withdraw dispatch (cmd_923b) ---
    #
    # Symmetric to the on_approved/on_rejected/on_withdrawn dispatch modules
    # above, but unconditional -- no emit_hook opt-in -- since these are
    # validation sockets (like validateCustomRules), not opt-in side-effect
    # hooks. beforeApprove/beforeReject apply to every entity declaring
    # x-approval at all (approve/reject are always reachable regardless of
    # what an entity's x-approval block actually configures); beforeWithdraw
    # is scoped to withdrawable_entities (x-approval.on_withdrawn declared)
    # only, since withdrawal itself is blocked upstream (hasOnWithdrawn) for
    # any entity that doesn't declare it -- a stub without that scoping
    # would be dead code (see service_before_withdraw_stub.ts.jinja2).
    approval_entities = []
    for def_key, def_val in defs.items():
        if not def_key.startswith('__'):
            continue
        x_approval = approval_key.get(def_val)
        if not x_approval:
            continue
        def_key = def_key[2:]
        approval_entities.append({
            'snake_name': def_key,
            'pascal_name': to_pascal_case(def_key),
        })
    _write(
        out / 'lib' / 'approval_request' / 'on_before_approve_dispatch.ts',
        _render(env, 'on_before_approve_dispatch.ts.jinja2', {'approval_entities': approval_entities}),
    )
    print(f'  Pre-approval dispatch → lib/approval_request/on_before_approve_dispatch.ts ({len(approval_entities)} entities)')
    for ent in approval_entities:
        _write_stub(
            out / 'lib' / ent['snake_name'] / 'service_before_approve.ts',
            _render(env, 'service_before_approve_stub.ts.jinja2', ent),
        )
        print(f"  Pre-approval stub → lib/{ent['snake_name']}/service_before_approve.ts")

    _write(
        out / 'lib' / 'approval_request' / 'on_before_reject_dispatch.ts',
        _render(env, 'on_before_reject_dispatch.ts.jinja2', {'approval_entities': approval_entities}),
    )
    print(f'  Pre-rejection dispatch → lib/approval_request/on_before_reject_dispatch.ts ({len(approval_entities)} entities)')
    for ent in approval_entities:
        _write_stub(
            out / 'lib' / ent['snake_name'] / 'service_before_reject.ts',
            _render(env, 'service_before_reject_stub.ts.jinja2', ent),
        )
        print(f"  Pre-rejection stub → lib/{ent['snake_name']}/service_before_reject.ts")

    _write(
        out / 'lib' / 'approval_request' / 'on_before_withdraw_dispatch.ts',
        _render(env, 'on_before_withdraw_dispatch.ts.jinja2', {'withdrawable_entities': withdrawable_entities}),
    )
    print(f'  Pre-withdrawal dispatch → lib/approval_request/on_before_withdraw_dispatch.ts ({len(withdrawable_entities)} entities)')
    for ent in withdrawable_entities:
        _write_stub(
            out / 'lib' / ent['snake_name'] / 'service_before_withdraw.ts',
            _render(env, 'service_before_withdraw_stub.ts.jinja2', ent),
        )
        print(f"  Pre-withdrawal stub → lib/{ent['snake_name']}/service_before_withdraw.ts")

    # --- Scheduled tasks (lib/{entity}/service_scheduled.ts + lib/scheduled-tasks/
    #     registry.ts + app/api/scheduled-tasks/[task]/route.ts) ---
    #
    # cmd_750 / subtask_741a design: a generic recurring-execution mechanism, not an
    # expires_at-specific one. Any entity may declare `x-scheduled-task` to register a
    # filtered row-scan + per-row handler call under a task_id; expires_at-based release
    # is its first user, not a special case baked into the generator. Unlike the approval
    # dispatch above, there is no parent feature gate — the key stands on its own.
    #
    # cmd_790 extends this with a second, entity-agnostic mode: top-level
    # `x-scheduled-tasks` (plural) registers a task with no row selection at
    # all -- generate.py calls its handler directly, once, per run. This is
    # for operations that span many entities/tables or an entire table with
    # no filter (a full demo-data reset was the motivating case), where the
    # single-entity, filter-required row scan above does not fit. Both modes
    # share one task_id/registry-key namespace (`_scheduled_task_ids_seen`)
    # and feed the same TASK_REGISTRY + vercel.json `crons` array below --
    # the dispatcher route and registry are unaware which mode produced any
    # given entry.
    scheduled_task_entities = []
    _scheduled_task_ids_seen = {}
    for def_key, def_val in defs.items():
        if not def_key.startswith('__'):
            continue
        x_scheduled = def_val.get('x-scheduled-task')
        if not x_scheduled:
            continue
        def_key = def_key[2:]
        task_id = x_scheduled['task_id']
        if task_id in _scheduled_task_ids_seen:
            raise ValueError(
                f"x-scheduled-task: task_id {task_id!r} is declared by both "
                f"{_scheduled_task_ids_seen[task_id]!r} and {def_key!r} — task_id "
                f"must be unique across the schema (it doubles as the registry key "
                f"and the /api/scheduled-tasks/[task] URL segment)."
            )
        _scheduled_task_ids_seen[task_id] = def_key
        xfilter = x_scheduled.get('filter') or {}
        scheduled_task_entities.append({
            'snake_name': def_key,
            'pascal_name': to_pascal_case(def_key),
            'task_id': task_id,
            'handler': x_scheduled['handler'],
            'interval': x_scheduled.get('interval', ''),
            'depends_on': list(x_scheduled.get('depends_on') or []),
            'expires_at_before_now': bool(xfilter.get('expires_at_before_now', False)),
            'status_in': xfilter.get('status_in') or [],
            'module_path': def_key,
            'run_name': to_camel_case(def_key) + 'Run',
        })

    for ent in scheduled_task_entities:
        _write(
            out / 'lib' / ent['snake_name'] / 'service_scheduled.ts',
            _render(env, 'service_scheduled.ts.jinja2', ent),
        )
        print(f"  Scheduled task → lib/{ent['snake_name']}/service_scheduled.ts (task_id={ent['task_id']})")
        _write_stub(
            out / 'lib' / ent['snake_name'] / 'service_scheduled_handler.ts',
            _render(env, 'service_scheduled_handler_stub.ts.jinja2', ent),
        )
        print(f"  Scheduled task handler stub → lib/{ent['snake_name']}/service_scheduled_handler.ts")

    # Bulk (entity-agnostic) scheduled tasks — cmd_790.
    scheduled_task_bulk_entities = []
    for x_scheduled_bulk in (schema.get('x-scheduled-tasks') or []):
        task_id = x_scheduled_bulk['task_id']
        if task_id in _scheduled_task_ids_seen:
            raise ValueError(
                f"x-scheduled-tasks: task_id {task_id!r} is also declared by "
                f"{_scheduled_task_ids_seen[task_id]!r} — task_id must be unique "
                f"across the schema (entity-level x-scheduled-task and top-level "
                f"x-scheduled-tasks share one namespace)."
            )
        _scheduled_task_ids_seen[task_id] = 'x-scheduled-tasks (bulk, no entity)'
        module_path = f'scheduled-tasks/{task_id}'
        scheduled_task_bulk_entities.append({
            'task_id': task_id,
            'handler': x_scheduled_bulk['handler'],
            'interval': x_scheduled_bulk.get('interval', ''),
            'depends_on': list(x_scheduled_bulk.get('depends_on') or []),
            'module_path': module_path,
            'run_name': to_camel_case(task_id) + 'Run',
        })

    for ent in scheduled_task_bulk_entities:
        _write(
            out / 'lib' / ent['module_path'] / 'service_scheduled.ts',
            _render(env, 'service_scheduled_bulk.ts.jinja2', ent),
        )
        print(f"  Scheduled task (bulk) → lib/{ent['module_path']}/service_scheduled.ts (task_id={ent['task_id']})")
        _write_stub(
            out / 'lib' / ent['module_path'] / 'service_scheduled_handler.ts',
            _render(env, 'service_scheduled_bulk_handler_stub.ts.jinja2', ent),
        )
        print(f"  Scheduled task (bulk) handler stub → lib/{ent['module_path']}/service_scheduled_handler.ts")

    all_scheduled_tasks = scheduled_task_entities + scheduled_task_bulk_entities

    # Always emitted (mirrors resolve_target.ts / on_approved_dispatch.ts above) —
    # a fixed, entity-count-independent pair. New tasks register into
    # TASK_REGISTRY; this route itself never changes.
    _write(
        out / 'lib' / 'scheduled-tasks' / 'registry.ts',
        _render(env, 'scheduled_task_registry.ts.jinja2', {'scheduled_task_entities': all_scheduled_tasks}),
    )
    print(f'  Scheduled task registry → lib/scheduled-tasks/registry.ts ({len(all_scheduled_tasks)} task(s))')
    _write(
        out / 'lib' / 'scheduled-tasks' / 'run-guard.ts',
        _render(env, 'scheduled_task_run_guard.ts.jinja2', {'has_tasks': bool(all_scheduled_tasks)}),
    )
    print('  Scheduled task completion-record guard → lib/scheduled-tasks/run-guard.ts')
    if all_scheduled_tasks:
        inject_scheduled_task_run_into_schema(out / 'prisma' / 'schema.prisma')
        # Admin page over the completion records (run status, why a task did not
        # run, rerun / mark resolved / skip). Emitted only with the table it reads.
        for template, target in _SCHEDULED_TASK_ADMIN_FILES:
            _write(out / target, _render(env, template, {}))
        print('  Scheduled task admin page → app/[locale]/scheduled_task_run')
    _write(
        out / 'lib' / 'scheduled-tasks' / 'dependencies.ts',
        _render(env, 'scheduled_task_dependencies.ts.jinja2', {'scheduled_task_entities': all_scheduled_tasks}),
    )
    print('  Scheduled task dependency graph → lib/scheduled-tasks/dependencies.ts')
    _write(
        out / 'app' / 'api' / 'scheduled-tasks' / '[task]' / 'route.ts',
        _render(env, 'scheduled_task_route.ts.jinja2', {}),
    )
    print('  Scheduled task dispatcher route → app/api/scheduled-tasks/[task]/route.ts')

    # vercel.json `crons` (cmd_781) — Vercel-only; GCP (x-cloud:gcp) uses
    # Cloud Scheduler instead and never reads vercel.json for this.
    if cloud_enabled and cloud_provider == 'gcp':
        print('  Skipped vercel.json crons (x-cloud:gcp — see docs/knowledge/scheduled-task-operations.md)')
    else:
        _write_vercel_json_crons(out / 'vercel.json', all_scheduled_tasks)

    # --- Search templates (lib/search/helpers.ts + app/api/search/route.ts) ---
    # DP-3: default_scope from x-generator.search.default_scope.
    #   'opt_in' (default) — only entities with x-generate.search: true are searchable
    #   'all'              — all entities searchable; exclude with x-generate.search: false
    gen_config = schema.get('x-generator', {})
    search_default_scope = gen_config.get('search', {}).get('default_scope', 'opt_in')

    search_entities = []
    for entity in entities:
        model      = entity['model']
        parent     = entity['parent']
        def_key    = entity['definition_key']
        gen_cfg    = entity.get('generate_config', {})
        detail_def = schema['definitions'].get(def_key, {}) or {}
        # base_def: the raw entity backing `model` (properties/x-display/x-audit
        # live here). Prefer the '__'-prefixed raw form; fall back to the bare
        # view for entities with no raw counterpart (e.g. 'setting', which
        # proxies the 'user' view instead of having its own raw twin).
        base_def   = schema['definitions'].get(f'__{model}', {}) or schema['definitions'].get(model, {}) or {}

        resolved = _resolve_search_columns(entity, schema, search_default_scope, report=True)
        if resolved is None:
            continue
        xsearch           = resolved['xsearch']
        text_fields       = resolved['text_fields']
        bigm_fields       = resolved['bigm_fields']
        trgm_index_fields = resolved['trgm_index_fields']

        snippet_field = xsearch.get('snippet_field')
        if snippet_field is None:
            # Priority: x-display primary → first text_field
            primary = _get_primary_display_field([detail_def, base_def])
            snippet_field = primary if (primary and primary in text_fields) else text_fields[0]

        # Build SQL fragments used inside the Jinja2 template
        # ts_vector_fields_sql: concat of all text fields, COALESCE-wrapped
        ts_parts = " || ' ' || ".join(f"COALESCE({f}, '')" for f in text_fields)

        # similarity_fields_sql: GREATEST(similarity(f1, q), similarity(f2, q), ...)
        sim_exprs = ', '.join(f"similarity(COALESCE({f}, ''), ${{q}})" for f in text_fields)

        # similarity_where_sql: the `%` operator form, not `similarity(a, b) >
        # threshold` — the function-call form is opaque to the planner and
        # never uses the trgm GIN index, regardless of whether it exists
        # (confirmed via EXPLAIN ANALYZE, cmd_1162 Phase 2 / Issue #725 fix
        # (b)). `%` reads its threshold from the `pg_trgm.similarity_threshold`
        # session GUC, which already defaults (at the PostgreSQL level) to
        # _SEARCH_SIMILARITY_THRESHOLD — see search_helpers.ts.jinja2's
        # buildSearchQuery for why no explicit SET is needed.
        sim_where_single = ' OR '.join(
            f"COALESCE({f}, '') % ${{q}}" for f in text_fields
        )

        # bigm_where_sql: ILIKE containment check (gin_trgm_ops accelerates ILIKE '%q%').
        # C3=A: use pg_trgm (Cloud SQL compatible) instead of pg_bigm (Cloud SQL unsupported).
        # pg_trgm's GIN index (gin_trgm_ops) accelerates ILIKE on Cloud SQL.
        # ILIKE '%'||q||'%' correctly matches mid-string Japanese (e.g. '権限' in '一般権限を...').
        bigm_where_single = ' OR '.join(
            f"COALESCE({f}, '') ILIKE '%' || ${{q}} || '%'" for f in bigm_fields
        )
        # bigm_similarity_fields_sql: containment-based rank score (0.0 or 1.0).
        # Wrapped in GREATEST(...) * 0.5 by the Jinja2 template.
        bigm_sim_exprs = ', '.join(
            f"CASE WHEN COALESCE({f}, '') ILIKE '%' || ${{q}} || '%' THEN 1.0 ELSE 0.0 END::float8"
            for f in bigm_fields
        )

        # Prisma model is lowercase (matches Prisma model definition)
        prisma_model = model  # e.g. 'organization'

        # DP-a: derive authorization variables from model definition (replaces org_filter/has_creator_filter)
        # DP-c: x-search.org_id_field allows filtering by a non-standard column (e.g. 'id' for organization)
        all_props = {}
        for item in (base_def if isinstance(base_def, dict) else {}).get('properties', {}).items():
            all_props[item[0]] = item[1]
        org_id_field_override = xsearch.get('org_id_field', None)
        has_organization_id = 'organization_id' in all_props
        should_filter_by_org = has_organization_id or (org_id_field_override is not None)
        effective_org_id_field = org_id_field_override if org_id_field_override else 'organization_id'
        # Mirrors build_context.py's org_relationship_optional (already used by
        # actions.ts.jinja2/getters.ts.jinja2/api_detail_route.ts.jinja2/
        # api_import_route.ts.jinja2): an org-scoped entity whose `organization`
        # FK is itself optional (organization_id nullable) needs its read-scope
        # filter to admit NULL rows too, or an org-less row becomes invisible to
        # every org-scoped actor, including its own creator. Guarded on
        # org_id_field_override is None: the override case (e.g.
        # x-search.org_id_field: 'id' for the organization entity itself)
        # points at a column that is never null (a primary key), so there is no
        # optional relationship to speak of there.
        org_relationship_optional = should_filter_by_org and org_id_field_override is None and not next(
            (r['required'] for r in get_parent_relationships(base_def, schema) if r['target'] == 'organization'),
            True,
        )
        # creator_id is always auto-injected by the code generator (present in every Prisma model)
        # assignee_id is entity-specific; check schema properties
        has_assignee_id = 'assignee_id' in all_props
        # x-self-only: same invariant as build<Entity>AccessWhere — the global
        # cross-entity search union must not surface another user's rows
        # through a side channel just because the per-entity page filters
        # them. Global search intentionally has no admin_bypass path (only
        # the dedicated get<Entity>Page/Detail/search<Entity>Options getters
        # do) — cross-entity full-text search is not the audited
        # investigation surface the bypass exists for.
        is_self_only, _ = get_self_only_flags(base_def if isinstance(base_def, dict) else {})

        # x-filter-values: mirrors build_context.py's filter_values read —
        # the VIEW entity's own declaration only (never the raw entity; see
        # build_user_schema.py's _VIEW_LEVEL_CONFIG_KEYS). Field-name
        # validity is already fail-closed-checked by build_context() earlier
        # in generate() for every entity, so no re-validation needed here.
        filter_values = detail_def.get('x-filter-values') or {}

        # Phase1+2: non-independent child entities searchable via the parent's page
        # (inline grid / embedded list children, and non-m2o flattened OTO relations).
        no_page_children = []

        # ---- Phase 1: children (inline grid / embedded list) ----
        for child in entity.get('children', []):
            child_name        = child['name']
            child_output_type = child.get('output_type')
            # skip non-grid/list (comments, etc.)
            if child_output_type not in (None, 'list'):
                continue
            # skip m2m (junction-table pattern, no parent_id in child)
            is_m2m = (child.get('relationship') or {}).get('type') == 'many-to-many'
            if is_m2m:
                continue
            # skip children with independent detail pages -- a different axis
            # from build_context.py's `is_independent` (cmd_1098: whether the
            # PARENT may add/edit/delete this child, gated on the child's own
            # new/edit/delete). This is "does the child have its own page to
            # route search results to at all", true for any x-generate flag
            # (even list/view-only), so it is deliberately left as bare
            # `bool(x-generate)` (reviewed, not changed, under cmd_1098).
            child_has_detail = bool(
                schema['definitions'].get(child_name, {}).get('x-generate')
            )
            if child_output_type == 'list' and child_has_detail:
                continue  # managed on its own page
            # derive text fields — x-display lives on the raw entity, so prefer
            # that; properties are resolved via the merged (raw+view) helper.
            child_base_def   = (
                schema['definitions'].get(f'__{child_name}', {})
                or schema['definitions'].get(child_name, {})
            )
            child_base_props = get_entity_properties(child_name, schema)
            child_text_fields = _derive_text_fields(child_base_props)
            if not child_text_fields:
                continue  # no searchable text
            _append_no_page_child(
                no_page_children, child_name, f'{model}_id',
                child_text_fields, child_base_def
            )

        # ---- Phase 2: flatten non-m2o (FK in target, pointing to parent) ----
        for fr in get_flatten_rels(parent, base_def, schema):
            if fr['is_m2o']:
                continue  # m2o flatten: FK in parent → skip (Phase3)
            target = fr['target']
            if bool(schema['definitions'].get(target, {}).get('x-generate')):
                continue  # target has own page (same page-existence axis as above, cmd_1098-reviewed)
            target_base_def   = (
                schema['definitions'].get(f'__{target}', {})
                or schema['definitions'].get(target, {})
            )
            target_base_props = get_entity_properties(target, schema)
            target_text_fields = _derive_text_fields(target_base_props)
            if not target_text_fields:
                continue
            _append_no_page_child(
                no_page_children, target, f'{model}_id',
                target_text_fields, target_base_def
            )

        search_entities.append({
            'entity_type':           parent,
            'model':                 prisma_model,
            'text_fields':           text_fields,
            'snippet_field':         snippet_field,
            'ts_vector_fields_sql':  ts_parts,
            'similarity_fields_sql': sim_exprs,
            'similarity_where_sql':  sim_where_single,
            # DP-a: authorization variables aligned with build<Entity>AccessWhere
            'should_filter_by_org':  should_filter_by_org,
            'org_id_field':          effective_org_id_field,
            'org_relationship_optional': org_relationship_optional,
            'has_assignee_id':       has_assignee_id,
            'is_self_only':          is_self_only,
            'filter_values':         filter_values,  # cmd_874/subtask_874f
            # Pre-computed TypeScript identifiers (avoids Jinja2/TypeScript ${{{...}}} delimiter conflict)
            'perms_ts_var':          f'{parent}Perms',
            'general_read_ts_var':   f'{parent}GeneralRead',
            'access_clauses_ts_var': f'{parent}AccessClauses',
            'access_where_ts_var':   f'{parent}AccessWhere',
            'or_clauses_ts_var':     f'{parent}OrClauses',
            'bigm_where_sql':            bigm_where_single,
            'bigm_similarity_fields_sql': bigm_sim_exprs,
            # Phase1+2: no_page_children search + parent-qualified ACL vars
            'no_page_children':             no_page_children,
            'parent_access_clauses_ts_var': f'{parent}ParentAccessClauses',
            'parent_access_where_ts_var':   f'{parent}ParentAccessWhere',
            'parent_or_clauses_ts_var':     f'{parent}ParentOrClauses',
            'bigm_fields':               bigm_fields,
            'trgm_index_fields':         trgm_index_fields,
        })

    # --- Trigram GIN index plan (one entry per Prisma model) ---
    # A column gets one `idx_<model>_<field>_gin_trgm_v2` COALESCE index however many features
    # name it: the cross-entity search (`trgm_index_fields` of a search entity) and the list
    # panel's `x-trigram-filter: true` columns share it. An entity that is not a search target
    # is indexed only for its `x-trigram-filter: true` columns. The legacy bare-column indexes
    # are left as they are.
    declared_trigram: dict[str, list[str]] = {}
    for entity in entities:
        extra = _trigram_filter_true_fields(_raw_properties(entity, schema))
        if extra:
            declared_trigram[entity['model']] = list(dict.fromkeys(declared_trigram.get(entity['model'], []) + extra))

    gin_index_entities: list[dict] = []
    for se in search_entities:
        gin_index_entities.append({
            'model':             se['model'],
            'trgm_index_fields': list(dict.fromkeys(se['trgm_index_fields'] + declared_trigram.get(se['model'], []))),
        })
    searched_models = {se['model'] for se in search_entities}
    for model, declared in declared_trigram.items():
        if model not in searched_models:
            gin_index_entities.append({'model': model, 'trgm_index_fields': declared})
    index_ctx_base = {
        'search_entities': search_entities, 'gin_index_entities': gin_index_entities,
    }

    if search_entities:
        # getAssociatedOrganizations/associatedOrgIds are only referenced
        # inside {% if entity.should_filter_by_org %} branches of
        # search_helpers.ts.jinja2 (top-level entities and no_page_children
        # alike) -- computing them unconditionally left them unused whenever
        # no search entity is org-scoped (lint finding).
        has_org_filtered_search_entity = any(
            e['should_filter_by_org'] for e in search_entities
        )
        search_ctx = {
            'search_entities': search_entities,
            'has_org_filtered_search_entity': has_org_filtered_search_entity,
            'similarity_threshold': _SEARCH_SIMILARITY_THRESHOLD,
        }
        _write(
            out / 'lib' / 'search' / 'helpers.ts',
            _render(env, 'search_helpers.ts.jinja2', search_ctx),
        )
        _write(
            out / 'app' / 'api' / 'search' / 'route.ts',
            _render(env, 'search_route.ts.jinja2', search_ctx),
        )
        _write(
            out / 'app' / '[locale]' / 'search' / 'page.tsx',
            _render(env, 'search_page.tsx.jinja2', search_ctx),
        )
        _write(
            out / 'app' / '[locale]' / 'search' / 'actions.ts',
            _render(env, 'search_actions.ts.jinja2', search_ctx),
        )
        entity_names = ', '.join(e['entity_type'] for e in search_entities)
        print(f'  Search routes → lib/search/helpers.ts + app/api/search/route.ts ({entity_names})')
        print(f'  Search UI page → app/[locale]/search/page.tsx + actions.ts')
    else:
        # DP-2: no searchable entities — delete stale search files to prevent broken imports
        print('  Search: no searchable entities — skipping search route generation')
        _stale_search_files = [
            out / 'lib' / 'search' / 'helpers.ts',
            out / 'app' / 'api' / 'search' / 'route.ts',
            out / 'app' / '[locale]' / 'search' / 'page.tsx',
            out / 'app' / '[locale]' / 'search' / 'actions.ts',
        ]
        for _stale in _stale_search_files:
            if _stale.exists():
                _stale.unlink()
                print(f'  Search: deleted stale {_stale.relative_to(out)}')

    # --- Trigram GIN index provisioning (cross-entity search and list panel search) ---
    # Issue #725 fix (a): wire ensureSearchIndexes() into Next.js's own instrumentation hook.
    # Vercel and GCP/Cloud Run both bootstrap through this same Next.js mechanism, so one
    # template reaches both deployment targets (unlike a provisioning-script hook, which GCP's
    # gcp-seed.sh would need duplicating for Vercel). CREATE INDEX CONCURRENTLY IF NOT EXISTS
    # makes ensureSearchIndexes() non-blocking and a fast no-op after the first successful
    # cold start. scripts/create-gin-indexes.sql remains as a manual/migration-time fallback.
    # Written whenever a search entity or an `x-trigram-filter` column exists.
    if gin_index_entities:
        _write(
            out / 'scripts' / 'create-gin-indexes.sql',
            _render(env, 'create_gin_indexes.sql.jinja2', index_ctx_base),
        )
        print(f'  Search GIN index script → scripts/create-gin-indexes.sql (apply with psql before test:e2e:cy:api)')
        _write(
            out / 'lib' / 'db-init.ts',
            _render(env, 'db_init.ts.jinja2', index_ctx_base),
        )
        print(f'  DB init → lib/db-init.ts (GIN indexes for gin_trgm_ops)')
    else:
        for _stale in (out / 'scripts' / 'create-gin-indexes.sql',):
            if _stale.exists():
                _stale.unlink()
                print(f'  Search: deleted stale {_stale.relative_to(out)}')

    # Issue #1304: instrumentation.ts is written for every app (onRequestError); its register()
    # hook, which provisions the GIN indexes, is rendered only when gin_index_entities is non-empty.
    _write(
        out / 'instrumentation.ts',
        _render(env, 'instrumentation.ts.jinja2', index_ctx_base),
    )
    print('  Instrumentation hooks → instrumentation.ts (onRequestError; register() when search indexes exist)')

    # --- docs/generated/index.md + app/[locale]/docs/page.mdx ---
    print('\nGenerating documentation index...')
    index_ctx = build_doc_index_context(entity_doc_summaries)
    index_md = _render(env, 'doc_index.md.jinja2', index_ctx)
    _write(doc_dir / 'index.md', index_md)
    _write(
        out / 'app' / '[locale]' / 'docs' / 'page.mdx',
        convert_md_to_mdx(index_md, link_prefix='docs/'),
    )

    # --- docs/generated/openapi.json (cmd_1154, ai-agent-integration-
    # design.md §7 Stage 1(a)): build artifact only -- see
    # generators_openapi.py's own header for why this is never served by
    # a deployed app by default. Written via the same _write() helper (and
    # therefore tracked in the same generate-code manifest) as every other
    # generated file, not a bespoke file-write path.
    openapi_document = assemble_openapi_document(openapi_entity_specs, mention_search=_has_any_mention)
    _write(
        doc_dir / 'openapi.json',
        json.dumps(openapi_document, indent=2, sort_keys=True) + '\n',
    )

    # --- Cypress test generation ---
    test_entities = [e for e in entities if e['generate_config'].get('test')]
    # db_ctx's test_entity_names (ALL_ENTITIES) is the actual set granted permissions
    # by grantAllEntityPermissions() at runtime — it's wider than test_entities alone
    # (e.g. an entity with x-generate.test: false but reached via another entity's
    # labelField still needs — and gets — a permission row). The permission entity's
    # own spec asserts an exact seed-only row count, so it must count this same set,
    # not just the raw test-spec entity list, or the two silently drift apart.
    _test_entity_names = sorted(e['parent'] for e in test_entities)
    # `_prisma_models` (parsed above for Prisma uniqueness facts) is reused here
    # so resetTestDatabase()'s deletion order also covers hand-written base
    # Prisma models invisible to `schema['definitions']` (Issue #614)
    # — see db_helpers_context's own docstring/comments for the full design.
    db_ctx = db_helpers_context(schema, test_entity_names=_test_entity_names, prisma_models=_prisma_models)
    # Permission rows db:grantAllPermissions seeds: one per test entity, plus the
    # Administrator's audit_log read row (Issue #1124: audit_log access comes
    # from a permission row, test_db_helpers.ts.jinja2 grantAllEntityPermissions).
    _test_entity_count = len(db_ctx['test_entity_names']) + (
        0 if 'audit_log' in db_ctx['test_entity_names'] else 1
    )
    cypress_support = out / 'cypress' / 'support'
    cypress_e2e    = out / 'cypress' / 'e2e'
    registry_infos = []

    if test_entities:
        print('\nGenerating Cypress tests...')
        for entity in test_entities:
            parent     = entity['parent']
            model      = entity['model']
            def_key    = entity['definition_key']
            children   = entity['children']
            gen_cfg    = entity['generate_config']

            print(f'  Test: {parent}')

            # helper.ts
            helper_ctx = helper_context(parent, children, schema, model, def_key, gen_cfg)
            _write(cypress_support / parent / 'helper.ts',
                   _render(env, 'test_helper.ts.jinja2', helper_ctx))
            # Hand-written dependency values for helper.ts. Write-once, and no
            # AUTO-GENERATED marker, so the orphan sweep never removes it.
            _write_stub(cypress_support / parent / 'helper_custom.ts',
                        _render(env, 'helper_custom_stub.ts.jinja2', {'parent': parent}))

            # e2e spec (desktop)
            spec_ctx = spec_context(parent, children, schema, model, def_key, gen_cfg, _test_entity_count)
            # Reuse helper_ctx's already-resolved primary_fk_dep and uses_call_seq
            # so both spec templates' beforeEach guard the per-test-case
            # callIndex reset task on the very predicate test_helper.ts.jinja2
            # used to decide whether _reset{{ pascal }}CallSeq() exists at all.
            spec_ctx['primary_fk_dep'] = helper_ctx.get('primary_fk_dep')
            spec_ctx['uses_call_seq'] = helper_ctx.get('uses_call_seq', False)
            spec_ctx['is_payment'] = payment_context(model, schema)['is_payment']
            _write(cypress_e2e / f'{parent}.cy.ts',
                   _prefix_unused_then_callback_params(_strip_unused_exact_re_helper(
                       _render(env, 'test_spec.cy.ts.jinja2', spec_ctx))))

            # e2e spec (mobile) — separate file under cypress/e2e/mobile/.
            # The mobile list view renders CardListClient instead of the
            # desktop DataGrid, so the assertions/selectors differ enough to
            # warrant their own spec rather than a viewport-switched variant
            # of the desktop one. Forms are responsive but currently share
            # the same FormUpsert at every viewport.
            _write(cypress_e2e / 'mobile' / f'{parent}.cy.ts',
                   _prefix_unused_then_callback_params(
                       _render(env, 'test_spec_mobile.cy.ts.jinja2', spec_ctx)))

            # api spec (only if api: true)
            if gen_cfg.get('api'):
                api_ctx = api_spec_context(parent, children, schema, model, def_key, gen_cfg, _test_entity_count)
                # Same threading as spec_ctx above — api_spec_context() computes
                # neither value, so without this the reset guard in
                # test_api_spec.cy.ts.jinja2 would be permanently falsy.
                api_ctx['primary_fk_dep'] = helper_ctx.get('primary_fk_dep')
                api_ctx['uses_call_seq'] = helper_ctx.get('uses_call_seq', False)
                # x-payment: POST answers { record, checkoutUrl } (api_route.ts.jinja2),
                # so the created row is under `record`, not at the top of the body.
                api_ctx['created_body'] = (
                    '.body.record' if payment_context(model, schema)['is_payment'] else '.body'
                )
                _write(cypress_e2e / 'api' / f'{parent}.cy.ts',
                       _prefix_unused_then_callback_params(
                           _render(env, 'test_api_spec.cy.ts.jinja2', api_ctx)))

            # reservation spec + helper (only for entities with x-reservation count mode)
            res_ctx = reservation_spec_context(parent, schema, children)
            if res_ctx:
                res_helper_ctx = reservation_helper_context(parent, schema, children)
                _write(cypress_support / parent / 'reservation_gen_helper.ts',
                       _render(env, 'test_reservation_helper.ts.jinja2', res_helper_ctx))
                _write(cypress_e2e / 'api' / f'{parent}_reservation_gen.cy.ts',
                       _render(env, 'test_reservation_spec.cy.ts.jinja2', res_ctx))

            registry_infos.append({
                'parent': parent,
                'model_name': model,
                'children': children,
                'definition_key': def_key,
                'primary_fk_dep': helper_ctx.get('primary_fk_dep'),
                'uses_call_seq': helper_ctx.get('uses_call_seq', False),
            })

        # Filter/sort wiring-check spec (cmd_1200(b)): one cross-entity spec,
        # not per-entity — auto-selects one representative (entity, column)
        # per ColumnFilterKind found among this schema's own (api:true,
        # test:true, list:true) entities and exercises FIELD_KINDS ->
        # buildFilter/buildOrderBy's real dispatch path via plain REST GET
        # queries against each consumer repo's own actual data. No new x-*
        # key. A kind absent from this schema is reported in the generated
        # file's own header comment, never silently omitted.
        filter_sort_matrix = select_filter_sort_representatives(entities, schema)
        _write(cypress_e2e / 'api' / '_filter_sort_matrix_gen.cy.ts',
               _render(env, 'test_filter_sort_matrix.cy.ts.jinja2', filter_sort_matrix))

    # Task registry (always generated — empty registry when test_entities is
    # empty is still valid TypeScript, keeping cypress.config.ts's import
    # resolvable regardless of schema test coverage).
    registry_ctx = tasks_registry_context(registry_infos, schema)
    _write(cypress_support / 'generated-tasks.ts',
           _render(env, 'test_tasks_registry.ts.jinja2', registry_ctx))

    # --- db-helpers.ts (always generated, not gated on test_entities) ---
    print('\nGenerating db-helpers.ts...')
    _write(out / 'cypress' / 'support' / 'db-helpers.ts',
           _render(env, 'test_db_helpers.ts.jinja2', db_ctx))

    # --- scripts/generated/seed-entities.ts ---
    # Consumed by scripts/grant-all-permissions.ts (dev/verification tool),
    # not by scripts/seed-baseline.ts — see seed_entities_context() docstring.
    print('\nGenerating seed-entities.ts...')
    seed_ctx = seed_entities_context(schema)
    _write(out / 'scripts' / 'generated' / 'seed-entities.ts',
           _render(env, 'seed_entities.ts.jinja2', seed_ctx))

    # --- i18n / config updates ---
    print('\nUpdating i18n and navigation config...')
    update_i18n_and_config(entities, schema, out, has_search=bool(search_entities))

    # --- Expo mobile app (footer tabs + drill-down from the same nav source) ---
    if mobile_enabled:
        print('\nGenerating mobile app...')
        resolve_mobile_create_forms(mobile_specs)
        resolve_mobile_view_links(mobile_specs)
        for mobile_spec in mobile_specs:
            generate_mobile_entity(mobile_spec, mobile_ctxs[mobile_spec['name']], schema, out / 'mobile', env)
            print(f'  Mobile screens → mobile/ ({mobile_spec["name"]})')
        generate_mobile_target(entities, schema, out, env, has_search=bool(search_entities), mobile_specs=mobile_specs,
                               has_mention=_has_any_mention,
                               search_entity_types=[e['entity_type'] for e in search_entities])
        for line in ineligible_log_lines(mobile_ineligible):
            print(line)
        _write(out / 'mobile' / 'MOBILE_ENTITIES.md', ineligible_note(mobile_ineligible))
    else:
        print('\nSkipping mobile app (x-generator.mobile.enabled is not true)')

    # --- upload/route.ts ---
    # One route for every storage backend (lib/attachment/storage.ts picks it from the environment).
    _write(
        out / 'app' / 'api' / 'upload' / 'route.ts',
        _render(env, 'upload_route.ts.jinja2', {}),
    )
    print('  Upload route → app/api/upload/route.ts')

    # --- Dockerfile + .dockerignore ---
    # Emitted for x-cloud:gcp and for any schema that declares scheduled tasks,
    # whatever the deployment provider: scripts/gcp-task-runner.sh builds the
    # task-runner image from them, and an app hosted on Vercel can still run its
    # nightly trigger there. Vercel ignores both files.
    is_gcp = cloud_enabled and cloud_provider == 'gcp'
    if is_gcp or schema_declares_scheduled_tasks(schema):
        _write(out / 'Dockerfile', _render(env, 'Dockerfile.jinja2', {}))
        print('  Container: Dockerfile → Dockerfile')

        _write(out / '.dockerignore', _render(env, '.dockerignore.jinja2', {}))
        print('  Container: .dockerignore → .dockerignore')

    # --- x-cloud opt-in: GCP Cloud Run artifacts ---
    if is_gcp:
        print('\nGenerating GCP Cloud Run artifacts (x-cloud:gcp opt-in)...')

        # next.config.ts — add output: 'standalone'
        next_config_path = out / 'next.config.ts'
        if next_config_path.exists():
            content = next_config_path.read_text(encoding='utf-8')
            if "output: 'standalone'" not in content:
                content = content.replace(
                    'const nextConfig: NextConfig = {\n',
                    "const nextConfig: NextConfig = {\n  output: 'standalone',\n",
                )
                next_config_path.write_text(content, encoding='utf-8')
                print('  Cloud: added output:standalone → next.config.ts')
            else:
                print('  Cloud: output:standalone already present in next.config.ts')
        else:
            print('  Cloud: next.config.ts not found — skipping standalone injection')

    # --- security manifest: every cell of the security test matrix that applies ---
    # Consumed by `npm run check:security-matrix`, which compares it with the
    # security-cell markers in the tests.
    _write(out / security_matrix.MANIFEST_FILENAME, json.dumps(
        security_matrix.build_manifest(security_matrix.load_matrix(), security_entity_flags),
        indent=2) + '\n')

    # --- cmd_941 gate (1): write-once side-effect asymmetry ---
    # Must run after every service_after_*.ts stub for this run has been
    # written (so the manifest's stub history reflects them) and before the
    # run is allowed to report success — see validate_write_once_stub_
    # asymmetry()'s docstring for why this is a generation-time gate despite
    # running at the end rather than the start.
    try:
        validate_write_once_stub_asymmetry(_stub_asymmetry_entries, _manifest)
    except SchemaValidationError as exc:
        print(f'\n{exc}', file=sys.stderr)
        sys.exit(1)

    # --- generation manifest (drives cleanup.py) ---
    # Written last so it reflects exactly what this run produced. Appended files
    # touched by update_i18n_and_config above are intentionally not listed.
    manifest_path = _manifest.write(out, schema_path)
    print(f'\nWrote manifest: {manifest_path} ({len(_manifest)} files)')

    if unsearchable_columns:
        # Issue #901: a list sorts and filters only by a column with an index of
        # its own (or an enum / boolean column). Printed every run so a schema
        # change that drops a column from search shows up in the gate log.
        print('\nList search: columns without an index are not sortable or filterable '
              '(add @@index([col]) to schema.prisma to make one searchable; '
              'docs/knowledge/list-filter-sort-column-type-dispatch.md):')
        for _entity_name, _cols in unsearchable_columns:
            print(f"  {_entity_name}: {', '.join(_cols)}")

    if _handwritten_notices:
        bar = '=' * 72
        print('\n' + bar)
        print('ACTION REQUIRED - hand-written files the generator cannot fill in')
        print(bar)
        print('New write-once stubs were created this run. They are NOT regenerated\n'
              'or overwritten, and cleanup never deletes them. Implement each one and\n'
              'commit it to version control so it survives a fresh rebuild:\n')
        for note in _handwritten_notices:
            print(note)
        print('\nSee docs/knowledge/code-generation-custom-extensions.md for the full list of extension points.')
        print(bar)

    print('\nCode generation complete!')


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    if len(sys.argv) < 3:
        print('Usage: python generate.py <schema.yaml> <output-dir>')
        print('Example: python generate.py ../../json_schema_db_table.yaml ../..')
        sys.exit(1)

    generate(sys.argv[1], sys.argv[2])
