"""app-generator #848: the Cypress helper grantAllEntityPermissions must grant what the real
seeded Administrator holds (SEED_ENTITY_GRANTS, which respects x-generate), not full CRUD on
every entity, so a spec cannot pass on a right that no real role has."""
from pathlib import Path

import jinja2

from generators_test import db_helpers_context

_TEMPLATES = Path(__file__).resolve().parent.parent / 'templates'


def _render_helper() -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(_TEMPLATES)), trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    ctx = db_helpers_context({'definitions': {}}, test_entity_names=['widget', 'category'])
    return env.get_template('test_db_helpers.ts.jinja2').render(**ctx)


def _grant_fn_body(rendered: str) -> str:
    start = rendered.index('export async function grantAllEntityPermissions')
    return rendered[start:rendered.index('\n}\n', start)]


def test_helper_imports_generated_seed_entity_grants() -> None:
    rendered = _render_helper()
    assert "import { SEED_ENTITY_GRANTS } from '../../scripts/generated/seed-entities';" in rendered


def test_grant_all_entity_permissions_takes_flags_from_seed_entity_grants() -> None:
    body = _grant_fn_body(_render_helper())
    assert 'SEED_ENTITY_GRANTS[entity]' in body
    for op in ('create', 'read', 'update', 'delete', 'import'):
        assert f'{op}: grant.{op},' in body, f'{op} must come from the seeded grant'


def test_grant_all_entity_permissions_does_not_hardcode_full_crud_per_permission_row() -> None:
    body = _grant_fn_body(_render_helper())
    data_block = body[body.index('prisma.permission.create'):]
    assert 'create: true' not in data_block
    assert 'update: true' not in data_block
    assert 'delete: true' not in data_block


# ---------------------------------------------------------------------------
# Issue #1491: every entity with a REST API gets a row, not only the ones with generated specs
# ---------------------------------------------------------------------------

def _split_pair(name: str, x_generate: dict, **view_keys) -> dict:
    return {
        f'__{name}': {'type': 'object', 'properties': {'id': {'type': 'string'}, 'name': {'type': 'string'}}},
        name: {'x-generate': x_generate, **view_keys, 'allOf': [{'$ref': f'#/definitions/__{name}'}]},
    }


_FULL = {'list': True, 'view': True, 'new': True, 'edit': True, 'delete': True}


def _schema() -> dict:
    defs: dict = {}
    defs.update(_split_pair('widget', {**_FULL, 'api': True, 'test': True}))
    # Hand-written specs: an API but no generated spec.
    defs.update(_split_pair('user_draft', {**_FULL, 'api': True, 'test': False}))
    # Pages but no API and no spec.
    defs.update(_split_pair('page_only', {**_FULL, 'api': False, 'test': False}))
    # Self-only with admin bypass: reached without a row.
    defs.update(_split_pair(
        'my_setting', {**_FULL, 'api': True, 'test': False},
        **{'x-self-only': {'admin_bypass': True}},
    ))
    # Embedded entity without x-generate (no pages, no route).
    defs['note'] = {'type': 'object', 'properties': {'id': {'type': 'string'}}}
    return {'definitions': defs}


def test_api_entity_without_generated_specs_is_granted() -> None:
    ctx = db_helpers_context(_schema(), test_entity_names=['widget'])
    assert ctx['test_entity_names'] == ['user_draft', 'widget']


def test_grant_set_leaves_out_non_api_self_only_bypass_and_embedded_entities() -> None:
    names = db_helpers_context(_schema(), test_entity_names=['widget'])['test_entity_names']
    assert 'page_only' not in names
    assert 'my_setting' not in names
    assert 'note' not in names


def test_rendered_all_entities_lists_the_api_entity() -> None:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(_TEMPLATES)), trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    ctx = db_helpers_context(_schema(), test_entity_names=['widget'])
    rendered = env.get_template('test_db_helpers.ts.jinja2').render(**ctx)
    block = rendered[rendered.index('export const ALL_ENTITIES = ['):]
    block = block[:block.index('];')]
    assert "'user_draft'," in block
    assert "'widget'," in block



def test_picker_target_without_api_but_with_screens_is_granted():
    """A form's picker calls search<Target>Options(), which checks read on the target even when the
    target has no REST API; without the grant the form refuses to render. An internal target
    (no screens, no API) still gets no row."""
    defs: dict = {}
    defs.update(_split_pair('run', {**_FULL, 'api': False, 'test': True}))
    defs.update(_split_pair('plan', {'list': True, 'view': True, 'api': False, 'test': False}))
    defs['__run']['properties']['plan_id'] = {
        'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': 'plan', 'labelField': 'name'},
    }
    defs['__run']['properties']['note_id'] = {
        'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': 'note', 'labelField': 'id'},
    }
    defs['note'] = {'type': 'object', 'properties': {'id': {'type': 'string'}}}
    names = db_helpers_context({'definitions': defs}, test_entity_names=['run'])['test_entity_names']
    assert names == ['plan', 'run'], names
