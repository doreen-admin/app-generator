# Bridge Interface Design

Design decisions for `x-bridge` children: how they are shown, written and secured. The schema
reference is `docs/knowledge/schema-yaml-configuration.md` §7.6.

---

## Decision (Issue #1453): the child is part of its parent

An `x-bridge` child is shown and written only as part of each parent listed in `x-bridge.parents`,
like a comment or an attachment:

| Topic | Rule |
|---|---|
| Screens and routes | The child has none. No list, view, new or edit page, no REST route, no Server Action of its own. |
| Organization | The child has no `organization_id`. A user reaches the children only through a parent they can read; writes go through a parent they can update. |
| Display | Each parent's view and create/edit screens embed the children as a DataGrid, like any DataGrid child: the bridge column, `id`, timestamps and creator/updater are not shown. |
| Other displays | `x-custom-component: {target: [upsert]}` on the bridge's array property replaces the grid on every parent with a hand-written component (the grid's contract), as `AttachmentSection` does for attachments. |
| Writes | Through the parent's own create/update only: Server Action, REST `POST` / `PUT`, bulk. |
| Split | Each part of a split parent gets a fresh, empty bridge row; the children stay with the parent. |

### Why

The earlier design (decisions AP-1 to AP-3) gave the child its own pages and a parent picker on its
create form: the service took `selectedParentType` / `selectedParentId`, looked the parent up and stored
its `<bridge>_id`. That path did not compile (the REST, bulk and Server Action callers never passed the
parent), it did not check the chosen parent's organization, the parent's embedded grid fetched the
child list from the client with stale permission flags, and a split part shared or lacked its bridge
row (Issue #1453). With the child inside the parent, every one of those concerns is the parent's: the
parent's routes already check permission and organization before the write, and there is no parent to
choose.

### How the write stays inside the parent

- **Create.** The bridge row is created with the children nested in it, in the parent's transaction:
  `tx.<bridge>.create({ data: { <children>: { create: [...] } } })`, then the parent with
  `<bridge>_id: <bridge>.id`.
- **Update.** After the parent row, `tx.<bridge>.update({ where: { id: <the parent's own <bridge>_id> },
  data: { <children>: { deleteMany, update, create } } })`. Prisma applies a nested `update` / `deleteMany`
  only to the rows related to that bridge row, so a child id of another parent fails (`P2025` → 404) and
  the transaction writes nothing. It is a separate statement because Prisma does not accept a nested
  relation write next to the unchecked scalar columns the parent update sets.
- **Read.** The getter includes `<bridge>: { include: { <children>: ... } }` and returns
  `detail.<children>` at the top level and `detail.<bridge>` as `{ id }` only (a nested copy would carry
  raw Decimal values over the Server-to-Client boundary). The stale-snapshot check reads both shapes.
- **Delete.** The parent's delete removes its bridge row; the children follow by `onDelete: Cascade`.

### Split

A part never shares the parent's bridge row (`<bridge>_id` is `@unique`). The split route creates one
empty bridge row per part for every one-to-one bridge FK of the entity (x-bridge, `commentable_id`,
`attachable_id`; `approvable_id` was already handled), so parts start with no children, comments or
attachments. That is not always what an app wants; an app that needs to copy or move children does it
in its own hook. `x-exclusive-parents` does the same today (its split copies only the parent's columns),
and folding it into `x-bridge` is the planned direction (future work).

### Verified by

- `code_generator/tests/test_bridge_fk_on_parent.py`, `test_bridge_validation.py`, `test_bridge_migration.py`
  (generation, validation, refused earlier forms);
- the security fixture (`code_generator/tests/fixtures/security_matrix_e2e_gate/`): `sx_memo` is an x-bridge
  child of `sx_order` and of the splittable `sx_split`; `cypress/e2e/bridge_children.cy.ts` writes memos
  through both parents, refuses another organization's parent (404) and an actor without update (403),
  refuses another parent's memo id (404), re-reads the database after each denial, and checks that split
  parts start empty.
