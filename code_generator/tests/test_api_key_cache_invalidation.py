"""
Regression tests for API key cache invalidation on delete (Issue #1397) and the
removal of stale API key role associations on update (Issue #1124).

lib/api-auth.ts keeps a per-process cache of API key hash -> key facts for up
to 5 minutes, and a cache hit returns the user id without reading the
database. Deleting a `user` row through the generated service must drop the
deleted rows' key hashes (api_key rows, removed by the cascade) from that cache
once the delete commits, so the keys stop authenticating on the instance that
handled the delete at once. Every other entity must not touch the cache.

Updating a `user` (its roles) or a `role` (its users) can take a role away from
a user; the generated update removes that role from the user's restricted API
keys inside the same transaction (pruneStaleApiKeyRoles, lib/api-key-scope.ts).
"""
import re

import pytest

from build_context import API_KEY_CACHE_MODELS, API_KEY_ROLE_PRUNE_MODELS
from test_permission_cache_invalidation import _render

CALL = 'for (const _hash of _deletedApiKeyHashes) invalidateApiKeyCache(_hash);'
COLLECT = "for (const _key of await tx.api_key.findMany({ where: { user_id: { in: ids } }, select: { key_hash: true } })) {"


def _delete_body(out: str) -> str:
    return re.search(r'export async function delete\w+\(.*?\n}\n', out, re.S).group(0)


def _update_body(out: str) -> str:
    return re.search(r'export async function update\w+\(.*?\n}\n', out, re.S).group(0)


def test_api_key_cache_models_is_user():
    assert API_KEY_CACHE_MODELS == {'user'}


@pytest.mark.parametrize('model', sorted(API_KEY_CACHE_MODELS))
def test_delete_drops_the_deleted_rows_api_keys_after_commit(model):
    out = _render(model)
    assert "import { invalidateApiKeyCache } from '@/lib/api-auth';" in out
    body = _delete_body(out)
    assert body.count(COLLECT) == 1
    assert body.count(CALL) == 1
    # Collected inside the transaction before the rows (and, by the cascade,
    # their keys) are deleted.
    tx_end = body.index('  });\n')
    assert body.index(COLLECT) < body.index('deleteMany({ where: { id: { in: ids } } })') < tx_end
    # Dropped only after the transaction committed.
    assert body.index(CALL) > tx_end
    # add/update do not touch the API key cache.
    assert out.count('invalidateApiKeyCache') == 2  # import + delete


def test_other_entities_do_not_touch_the_api_key_cache():
    for model in ('thing', 'role', 'permission'):
        out = _render(model)
        assert 'invalidateApiKeyCache' not in out
        assert '_deletedApiKeyHashes' not in out


def test_role_prune_models_are_user_and_role():
    assert API_KEY_ROLE_PRUNE_MODELS == {'user': 'userIds', 'role': 'roleIds'}


@pytest.mark.parametrize('model,arg', sorted(API_KEY_ROLE_PRUNE_MODELS.items()))
def test_update_prunes_stale_api_key_roles_in_its_transaction(model, arg):
    out = _render(model)
    assert "import { pruneStaleApiKeyRoles } from '@/lib/api-key-scope';" in out
    body = _update_body(out)
    call = f'await pruneStaleApiKeyRoles(tx, {{ {arg}: [id] }});'
    assert body.count(call) == 1
    # Inside the transaction, after the write and before the afterUpdate hook.
    assert body.index('prisma.$transaction(') < body.index(call) < body.index('await afterUpdate(tx, id);')
    # Only the update prunes: creating adds members, deleting a role cascades.
    assert out.count('pruneStaleApiKeyRoles') == 2  # import + update


def test_other_entities_do_not_prune_api_key_roles():
    for model in ('thing', 'permission'):
        assert 'pruneStaleApiKeyRoles' not in _render(model)
