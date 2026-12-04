// x-bridge children (Issue #1453): sx_memo belongs to sx_order and to the splittable sx_split through the
// internal sx_memoable bridge. It has no screens, routes or organization of its own; its rows are read and
// written only through the parent's REST routes (docs/knowledge/schema-yaml-configuration.md §7.6).
//
//   * the parent's POST / PUT write the memos, and its detail returns them at the top level
//   * a PUT through another organization's parent is refused (404) and an actor without the parent's
//     update permission is refused (403); each denial re-reads the memos and asserts nothing changed
//   * a memo of another parent cannot be edited by naming its id (404), and stays unchanged
//   * a split part gets a fresh, empty bridge row: the memos stay with the parent
import { expectDeniedFor, seedActorFromOtherOrganization, seedActorWithoutRole } from '../../support/security_helpers';
import { TEST_API_KEY } from '../../support/test-credentials';

type Row = { id: string } & Record<string, unknown>;
type Memo = { id: string; body: string; amount: string | null; sx_memoable_id: string };
type MemoInput = { id?: string; body: string; amount: string | null };

const headers = { 'X-API-Key': TEST_API_KEY };
const memosOf = (bridgeId: string) => ({ model: 'sx_memo', where: { sx_memoable_id: bridgeId } });

function detail(entity: string, id: string): Cypress.Chainable<Row> {
  return cy.request({ method: 'GET', url: `/api/${entity}/${id}`, headers }).then((res) => {
    expect(res.status).to.eq(200);
    return res.body as Row;
  });
}

/** The parent's own columns a PUT resends, plus the memos. */
function putBody(row: Row, memos: MemoInput[]): Record<string, unknown> {
  return { title: row.title, status: row.status, organization_id: row.organization_id, sx_memos: memos };
}

function putMemos(entity: string, row: Row, memos: MemoInput[]): Cypress.Chainable<Row> {
  return cy
    .request({ method: 'PUT', url: `/api/${entity}/${row.id}`, headers, body: putBody(row, memos), failOnStatusCode: false })
    .then((res) => {
      expect(res.status, JSON.stringify(res.body)).to.eq(200);
      return detail(entity, row.id);
    });
}

function storedMemos(bridgeId: string): Cypress.Chainable<Memo[]> {
  return cy.task<Memo[]>('security:snapshot', memosOf(bridgeId)).then((rows) =>
    [...rows].sort((a, b) => a.body.localeCompare(b.body)),
  );
}

describe('x-bridge child sx_memo, written through its parents', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
    Cypress.session.clearAllSavedSessions();
  });

  it('creates, returns, edits and drops memos through the parent REST routes', () => {
    cy.task<Row[]>('db:populateSxOrder', 1).then(([seeded]) => {
      cy.request({
        method: 'POST',
        url: '/api/sx_order',
        headers,
        body: {
          title: `memo order ${Date.now()}`,
          organization_id: seeded.organization_id,
          sx_memos: [
            { body: 'first', amount: '12.50' },
            { body: 'second', amount: null },
          ],
        },
        failOnStatusCode: false,
      }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.be.oneOf([200, 201]);
        const id = res.body.id as string;
        detail('sx_order', id).then((order) => {
          const memos = order.sx_memos as Memo[];
          expect(memos.map((m) => m.body).sort()).to.deep.eq(['first', 'second']);
          expect(Number(memos.find((m) => m.body === 'first')!.amount)).to.eq(12.5);
          // The bridge row goes out as its id only; its children are the top-level list.
          expect(order.sx_memoable).to.deep.eq({ id: order.sx_memoable_id });
          memos.forEach((m) => expect(m.sx_memoable_id).to.eq(order.sx_memoable_id));

          const first = memos.find((m) => m.body === 'first')!;
          putMemos('sx_order', order, [
            { id: first.id, body: 'first edited', amount: '3.00' },
            { body: 'third', amount: null },
          ]).then(() => {
            storedMemos(order.sx_memoable_id as string).then((rows) => {
              expect(rows.map((r) => r.body)).to.deep.eq(['first edited', 'third']);
              expect(rows.find((r) => r.body === 'first edited')!.id, 'an edited row keeps its id').to.eq(first.id);
            });
          });
        });
      });
    });
  });

  it('refuses memos written through another organization\'s order (404) and leaves them unchanged', () => {
    // The parent's PUT is the only write path of its memos, so the denial claims the parent's update cell.
    // security-cell: entity=sx_order operation=update case=cross_org
    cy.task<Row[]>('db:populateSxOrder', 1).then(([seeded]) => {
      detail('sx_order', seeded.id).then((order) => {
        putMemos('sx_order', order, [{ body: 'kept', amount: null }]).then((withMemo) => {
          seedActorFromOtherOrganization('sx_order', order.id).then(({ actor, targetId }) => {
            expectDeniedFor({
              cell: { entity: 'sx_order', operation: 'update', case: 'cross_org' },
              status: 404,
              actor,
              request: {
                method: 'PUT',
                url: `/api/sx_order/${targetId}`,
                body: putBody(withMemo, [{ body: 'injected across organizations', amount: null }]),
              },
              persistence: { model: 'sx_memo', where: { sx_memoable_id: withMemo.sx_memoable_id } },
            });
          });
        });
      });
    });
  });

  it('refuses memos written through another organization\'s split record (404) and leaves them unchanged', () => {
    // security-cell: entity=sx_split operation=update case=cross_org
    cy.task<Row[]>('db:populateSxSplit', 1).then(([seeded]) => {
      detail('sx_split', seeded.id).then((split) => {
        putMemos('sx_split', split, [{ body: 'kept', amount: null }]).then((withMemo) => {
          seedActorFromOtherOrganization('sx_split', split.id).then(({ actor, targetId }) => {
            expectDeniedFor({
              cell: { entity: 'sx_split', operation: 'update', case: 'cross_org' },
              status: 404,
              actor,
              request: {
                method: 'PUT',
                url: `/api/sx_split/${targetId}`,
                body: putBody(withMemo, []),
              },
              persistence: { model: 'sx_memo', where: { sx_memoable_id: withMemo.sx_memoable_id } },
            });
          });
        });
      });
    });
  });

  it('refuses an actor without the parent\'s update permission (403) and leaves the memos unchanged', () => {
    // security-cell: entity=sx_order operation=update case=permission_denied
    cy.task<Row[]>('db:populateSxOrder', 1).then(([seeded]) => {
      detail('sx_order', seeded.id).then((order) => {
        putMemos('sx_order', order, [{ body: 'kept', amount: null }]).then((withMemo) => {
          seedActorWithoutRole('sx_order').then((actor) => {
            expectDeniedFor({
              cell: { entity: 'sx_order', operation: 'update', case: 'permission_denied' },
              status: 403,
              actor,
              request: {
                method: 'PUT',
                url: `/api/sx_order/${order.id}`,
                body: putBody(withMemo, []),
              },
              persistence: { model: 'sx_memo', where: { sx_memoable_id: withMemo.sx_memoable_id } },
            });
          });
        });
      });
    });
  });

  it('cannot edit a memo of another order by naming its id (404), and that memo stays unchanged', () => {
    cy.task<Row[]>('db:populateSxOrder', 2).then(([a, b]) => {
      detail('sx_order', b.id).then((orderB) => {
        putMemos('sx_order', orderB, [{ body: 'belongs to B', amount: null }]).then((withMemo) => {
          const foreign = (withMemo.sx_memos as Memo[])[0];
          detail('sx_order', a.id).then((orderA) => {
            storedMemos(withMemo.sx_memoable_id as string).then((before) => {
              cy.request({
                method: 'PUT',
                url: `/api/sx_order/${orderA.id}`,
                headers,
                body: putBody(orderA, [{ id: foreign.id, body: 'hijacked', amount: null }]),
                failOnStatusCode: false,
              }).then((res) => {
                expect(res.status, JSON.stringify(res.body)).to.eq(404);
              });
              storedMemos(withMemo.sx_memoable_id as string).then((after) => {
                expect(after).to.deep.eq(before);
              });
              storedMemos(orderA.sx_memoable_id as string).then((rows) => {
                expect(rows, 'nothing was written under order A either').to.deep.eq([]);
              });
            });
          });
        });
      });
    });
  });

  it('gives each split part a fresh, empty bridge row; the memos stay with the parent', () => {
    cy.task<Row[]>('db:populateSxSplit', 1).then(([seeded]) => {
      detail('sx_split', seeded.id).then((split) => {
        putMemos('sx_split', split, [{ body: 'stays with the parent', amount: null }]).then((withMemo) => {
          const suffix = Date.now();
          cy.request({
            method: 'POST',
            url: `/api/sx_split/${split.id}/actions/split`,
            headers,
            body: { parts: [{ title: `part A ${suffix}` }, { title: `part B ${suffix}` }] },
            failOnStatusCode: false,
          }).then((res) => {
            expect(res.status, JSON.stringify(res.body)).to.be.oneOf([200, 201]);
          });
          cy.task<Row[]>('security:snapshot', {
            model: 'sx_split',
            where: { title: { in: [`part A ${suffix}`, `part B ${suffix}`] } },
          }).then((parts) => {
            expect(parts).to.have.length(2);
            const bridges = parts.map((p) => p.sx_memoable_id as string);
            expect(new Set(bridges).size, 'each part has its own bridge row').to.eq(2);
            expect(bridges).not.to.include(withMemo.sx_memoable_id);
            bridges.forEach((bridgeId) => storedMemos(bridgeId).then((rows) => expect(rows).to.deep.eq([])));
          });
          storedMemos(withMemo.sx_memoable_id as string).then((rows) => {
            expect(rows.map((r) => r.body)).to.deep.eq(['stays with the parent']);
          });
        });
      });
    });
  });
});
