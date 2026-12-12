"""
The generated service writes can join an outer transaction (Issue #1502).

`add<Entity>` / `update<Entity>` / `delete<Entity>` open their transaction with `runInTransaction`
(lib/_transaction.ts), which runs on the caller's transaction inside `joinTransaction`. The work they do only
after the commit (notifications, cache invalidation, removing stored files) goes through `afterCommit`, so it
waits for the outer commit. lib/_transaction.test.ts tests the runtime; these tests pin the generated wiring.

Run:
    cd code_generator && python3 -m pytest tests/test_service_join_transaction.py -v
"""
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from build_context import build_context
from generate import _drop_unused_prisma_import
from generate_types import extract_entities
from generators import service_context

_CUID = {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'}
_ALL_TRUE = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True, 'api': True, 'test': True}


def _schema(with_assignee: bool) -> dict:
    props = {'id': _CUID, 'name': {'type': 'string', 'minLength': 1}}
    if with_assignee:
        props['assignee_id'] = {
            'type': ['string', 'null'],
            'pattern': '^c[a-z0-9]{24,}$',
            'x-relationship': {'type': 'many-to-one', 'target': 'user', 'labelField': 'name'},
        }
    return {
        'definitions': {
            '__user': {'type': 'object', 'required': ['id', 'name'], 'properties': {'id': _CUID, 'name': {'type': 'string'}}},
            'user': {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': '#/definitions/__user'}]},
            '__ticket': {'type': 'object', 'required': ['id', 'name'], 'properties': props},
            'ticket': {'x-generate': _ALL_TRUE, 'allOf': [{'$ref': '#/definitions/__ticket'}]},
        }
    }


def _render(with_assignee: bool) -> str:
    schema = _schema(with_assignee)
    entity = next(e for e in extract_entities(schema) if e['parent'] == 'ticket')
    ctx = build_context(entity, schema)
    env = Environment(loader=FileSystemLoader(Path(__file__).parent.parent / 'templates'), trim_blocks=True, lstrip_blocks=True)
    return env.get_template('service.ts.jinja2').render(**{**ctx, **service_context(ctx, schema)})


def _body(out: str, name: str) -> str:
    start = out.index(f'export async function {name}(')
    end = out.find('\nexport ', start + 1)
    return out[start:end if end != -1 else len(out)]


def test_every_write_opens_its_transaction_through_run_in_transaction():
    out = _render(with_assignee=False)
    assert 'prisma.$transaction(' not in out
    for fn in ('addTicket', 'updateTicket', 'deleteTicket'):
        assert _body(out, fn).count('await runInTransaction(async (tx) => {') == 1, fn


def test_notifications_wait_for_the_commit():
    out = _render(with_assignee=True)
    assert "import { runInTransaction, afterCommit } from '@/lib/_transaction';" in out
    add = _body(out, 'addTicket')
    # The create's result is captured once the transaction returned, then read inside the deferred job.
    assert add.index('await runInTransaction(') < add.index('const _committed = result;') \
        < add.index('await afterCommit(async () => {') < add.index("notify(result.assignee_id, 'assigned'")
    upd = _body(out, 'updateTicket')
    assert upd.index('await runInTransaction(') < upd.index('await afterCommit(async () => {') \
        < upd.index("notify(_newAssigneeId, 'assigned'")


def test_no_after_commit_without_post_commit_work():
    out = _render(with_assignee=False)
    assert "import { runInTransaction } from '@/lib/_transaction';" in out
    assert 'afterCommit' not in out


def test_unused_prisma_import_is_dropped_and_a_used_one_kept():
    out = _render(with_assignee=False)
    stripped = _drop_unused_prisma_import(out)
    uses_prisma = 'prisma.' in out.replace("import prisma from '@/lib/prisma';\n", '', 1)
    assert ("import prisma from '@/lib/prisma';" in stripped) == uses_prisma
    code = "import prisma from '@/lib/prisma';\nimport { Prisma } from '@/app/generated/prisma/client';\n// prisma.x\n"
    assert _drop_unused_prisma_import(code) == "import { Prisma } from '@/app/generated/prisma/client';\n// prisma.x\n"
    used = code + 'await prisma.ticket.findMany();\n'
    assert _drop_unused_prisma_import(used) == used


def test_payment_create_refuses_to_join():
    tpl = (Path(__file__).parent.parent / 'templates' / 'service.ts.jinja2').read_text(encoding='utf-8')
    block = tpl[tpl.index('{% if is_payment %}\n  // x-payment opens the Checkout Session'):]
    assert block.index('if (isInJoinedTransaction()) {') < block.index('{% endif %}')
