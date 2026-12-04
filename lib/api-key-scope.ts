/**
 * Role associations of API keys (Issue #1124, docs/knowledge/api-key-scope.md).
 *
 * A restricted key acts only with the roles associated with it that its user
 * still holds. Deleting a role removes its association rows through the
 * database (implicit many-to-many). Taking a role away from a user must remove
 * the association too, so that giving the role back later does not bring it
 * back to the key: `pruneStaleApiKeyRoles()` does that inside the transaction
 * that changes the membership (the generated `user` and `role` services call
 * it; hand-written code that changes role membership must call it as well).
 *
 * Permission resolution (lib/authz.ts) also joins the user's current
 * membership, so a removal that missed this cleanup still grants nothing.
 */
import { SPECIAL_ROLE_NAMES } from '@/lib/authz';

type ApiKeyRoleTx = {
  api_key: {
    findMany: (args: {
      where: object;
      select: { id: true; user: { select: { roles: { select: { id: true } } } }; roles: { select: { id: true; name: true } } };
    }) => Promise<{ id: string; user: { roles: { id: string }[] }; roles: { id: string; name: string }[] }[]>;
    update: (args: { where: { id: string }; data: { roles: { disconnect: { id: string }[] } } }) => Promise<unknown>;
  };
};

/**
 * Removes, from the API keys of the given users and the keys associated with
 * the given roles, every association with a role the key's user no longer
 * belongs to. Creator / Assignee are never removed: every user holds them.
 * Returns the ids of the keys that changed.
 */
export async function pruneStaleApiKeyRoles(
  tx: unknown,
  target: { userIds?: string[]; roleIds?: string[] },
): Promise<string[]> {
  const client = tx as ApiKeyRoleTx;
  const or: object[] = [];
  if (target.userIds?.length) or.push({ user_id: { in: target.userIds } });
  if (target.roleIds?.length) or.push({ roles: { some: { id: { in: target.roleIds } } } });
  if (or.length === 0) return [];

  const keys = await client.api_key.findMany({
    where: { OR: or },
    select: {
      id: true,
      user: { select: { roles: { select: { id: true } } } },
      roles: { select: { id: true, name: true } },
    },
  });
  const changed: string[] = [];
  for (const key of keys) {
    const held = new Set(key.user.roles.map((r) => r.id));
    const stale = key.roles.filter((r) => !(SPECIAL_ROLE_NAMES as readonly string[]).includes(r.name) && !held.has(r.id));
    if (stale.length === 0) continue;
    await client.api_key.update({
      where: { id: key.id },
      data: { roles: { disconnect: stale.map((r) => ({ id: r.id })) } },
    });
    changed.push(key.id);
  }
  return changed;
}
