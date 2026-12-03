"""cmd_1124/subtask_1124c: an import-eligible entity carrying a writable
embedded DataGrid child (e.g. goods_receipt.lines) now converges through
service.ts the same way a childless entity already did (cmd_996, Issue
#93) -- the entity-level "Case E" ban that used to block this combination
is gone (see test_validate_state_machine_precondition.py's
TestFormerCaseIII_* class), and this file covers the actual convergence
implementation those tests assume but don't exercise: build_context.py's
import route generation no longer treats a non-empty
child_params_for_add/_for_update as a blocker, and the generated import
route passes an empty array/id-list literal for every such child on both
create and update (a CSV row has no column that could express nested child
rows, so "no children on import" -- the exact behavior the old raw-tx
fallback already had -- is preserved, just reached through
add/update{Parent} instead of a bare tx.model.create/update).

Fixture: goods_receipt (app-template develop's real shape, trimmed) --
the same schema test_validate_state_machine_precondition.py's
TestRealSchemaShapes uses for Case E, reused here at the build_context()/
template level.
"""
import pytest
from build_context import build_context


# PR2b (Issue #696 Stage 1): build_context() now reads and parses each
# x-state-machines pointer entry's .mmd file off disk (previously -- PR1 --
# it only recorded which (model, field) pairs were governed, as a name set,
# with no file I/O) -- see build_context.py's state_machine_diagrams
# comment. Every fixture below whose schema carries an x-state-machines
# pointer therefore needs a real, valid .mmd file backing it, matching that
# fixture's own status enum; chdir-ing into tmp_path (same convention as
# test_validate_state_machine_precondition.py) keeps these files from
# leaking between tests.
@pytest.fixture(autouse=True)
def _sm_tmp_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    sm_dir = tmp_path / 'sm'
    sm_dir.mkdir()
    (sm_dir / 'goods_receipt_status.mmd').write_text(
        'stateDiagram-v2\n'
        '[*] --> draft\n'
        'draft --> confirmed\n'
        'draft --> cancelled\n'
        'confirmed --> [*]\n'
        'cancelled --> [*]\n'
    )
    (sm_dir / 'widget_status.mmd').write_text(
        'stateDiagram-v2\n'
        '[*] --> draft\n'
        'draft --> submitted\n'
        'submitted --> approved\n'
        'approved --> [*]\n'
    )


def _goods_receipt_schema(with_state_machine: bool = True) -> dict:
    schema = {
        'definitions': {
            '__goods_receipt': {
                'type': 'object',
                'required': ['id', 'receipt_no'],
                'properties': {
                    'id': {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'},
                    'receipt_no': {'type': 'string'},
                    'status': {'type': 'string', 'enum': ['draft', 'confirmed', 'cancelled']},
                },
                'x-import-key': ['receipt_no'],
                'x-approval-lines': ['lines'],
            },
            'goods_receipt': {
                'allOf': [
                    {'$ref': '#/definitions/__goods_receipt'},
                    {
                        'type': 'object',
                        'required': ['lines'],
                        'properties': {
                            'lines': {'type': 'array', 'items': {'$ref': '#/definitions/goods_receipt_line'}},
                        },
                    },
                ],
                'x-generate': {
                    'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True,
                    'api': True, 'invalidate': False, 'test': True,
                },
            },
            '__goods_receipt_line': {
                'type': 'object',
                'required': ['id', 'goods_receipt_id'],
                'properties': {
                    'id': {'type': 'string', 'pattern': '^c[a-z0-9]{24,}$'},
                    'goods_receipt_id': {'type': 'string'},
                    'status': {'type': 'string', 'enum': ['pending', 'split', 'rejected']},
                },
            },
            'goods_receipt_line': {
                'allOf': [{'$ref': '#/definitions/__goods_receipt_line'}],
                'x-generate': {
                    'list': True, 'view': True, 'new': False, 'edit': False, 'delete': False,
                    'api': False, 'invalidate': False, 'test': True,
                },
            },
        },
    }
    if with_state_machine:
        schema['x-state-machines'] = {'goods_receipt.status': 'sm/goods_receipt_status.mmd'}
    return schema


def _goods_receipt_entity() -> dict:
    return {
        'parent': 'goods_receipt',
        'model': 'goods_receipt',
        'definition_key': 'goods_receipt',
        'children': [
            {'name': 'goods_receipt_line', 'property_name': 'lines',
             'output_type': None, 'file_type': None, 'relationship': None},
        ],
        'generate_config': {
            'list': True, 'view': True, 'new': True, 'edit': True,
            'delete': True, 'api': True, 'test': True, 'fields': None,
        },
    }


def _render_import_route(ctx: dict) -> str:
    from generate import _make_env
    env = _make_env()
    return env.get_template('api_import_route.ts.jinja2').render(**ctx)


class TestEmbeddedChildImportConverges:
    """goods_receipt: import-eligible, writable embedded child (`lines`).
    Used to block convergence entirely; now converges."""

    def test_import_eligible_true_despite_writable_child(self):
        ctx = build_context(_goods_receipt_entity(), _goods_receipt_schema())
        assert ctx['child_params_for_add'], (
            'fixture sanity check: goods_receipt.lines must actually be a '
            'write_ch member (non-empty child_params_for_add) or this test '
            'proves nothing about the convergence-despite-a-child case'
        )
        assert ctx['import_eligible'] is True

    def test_import_service_child_args_is_empty_array_literal_per_child(self):
        ctx = build_context(_goods_receipt_entity(), _goods_receipt_schema())
        assert ctx['import_service_child_args'] == '[]'

    def test_rendered_route_calls_service_functions_with_child_args(self):
        ctx = build_context(_goods_receipt_entity(), _goods_receipt_schema())
        rendered = _render_import_route(ctx)
        assert "import { addGoodsReceipt, updateGoodsReceipt } from '@/lib/goods_receipt/service';" in rendered
        # CSV rows can't express nested child rows. On create, `lines` must
        # be an explicit empty array, not omitted (omitting it would be a
        # TS2554 arity mismatch against addGoodsReceipt's declared
        # signature). On update, an empty array would replace the row's
        # existing lines with nothing (Issue #777), so the row's current
        # lines are read back and passed through unchanged instead.
        assert 'await addGoodsReceipt(actorId,' in rendered
        assert 'await updateGoodsReceipt(actorId, action.id,' in rendered
        for line in rendered.splitlines():
            if 'await addGoodsReceipt(actorId,' in line:
                assert line.rstrip().endswith('[]);'), (
                    f"expected the create call's last argument to be the "
                    f"empty child-array literal, got: {line!r}"
                )
            if 'await updateGoodsReceipt(actorId, action.id,' in line:
                assert 'prisma.goods_receipt.findUnique({ where: { id: action.id }, select: { lines: { select: { id: true' in line, (
                    f"expected the update call to pass the row's current "
                    f"lines, got: {line!r}"
                )
                assert not line.rstrip().endswith('[], null);'), (
                    f"the update call must not clear lines with an empty "
                    f"child-array literal, got: {line!r}"
                )

    def test_no_raw_tx_fallback_emitted(self):
        ctx = build_context(_goods_receipt_entity(), _goods_receipt_schema())
        rendered = _render_import_route(ctx)
        # cmd_1127: the raw-tx fallback branch was deleted from the template
        # entirely (it's unreachable now that every import_eligible entity
        # converges) -- its commit code must not appear.
        assert 'await prisma.$transaction(async (tx) =>' not in rendered
        assert 'await tx.goods_receipt.create(' not in rendered
        assert 'await tx.goods_receipt.update(' not in rendered

    def test_governed_field_not_flagged_unimportable_or_dropped_from_field_specs(self):
        """`status` still flows through add/updateGoodsReceipt
        (validateOnAdd/Update) like any other field at the
        import_unimportable_columns / import_field_specs level -- those two
        mechanisms are unaffected by state-machine governance, and remain
        exactly as they'd be for a plain (non-governed) status field. There
        is no separate field-level import lockout: transition legality is
        an ordinary write-path check like any other constraint, enforced by
        the write path itself rather than by excluding the column from
        import."""
        ctx = build_context(_goods_receipt_entity(), _goods_receipt_schema())
        assert 'status' not in ctx['import_unimportable_columns']
        assert any(spec['name'] == 'status' for spec in ctx['import_field_specs'])
