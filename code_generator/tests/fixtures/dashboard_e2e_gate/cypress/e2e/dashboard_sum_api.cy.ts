// Hand-written -- not part of the generated entity test set.
// A dashboard widget that sums a numeric field instead of counting records (Issue #1473), through
// POST /api/dashboard/aggregate and the dashboard REST routes, on dg_ticket: the sum of a Decimal column (amount) and
// of an Int column (points) on every aggregate path (single, two-field, time-bucketed single and two-field), exact
// Decimal sums, the refusals of an aggregate / value field that does not fit, and that a sum never reaches past the
// caller's permission or organization.
import { TEST_API_KEY } from '../../support/test-credentials';

const asKey = (key = TEST_API_KEY) => ({ 'X-API-Key': key });

type Ids = { org: string; t1: string; t2: string; t3: string; t4: string };

// Four tickets:
//   t1 "Login bug"    open,   3 points,  10.10, due 2026-01-10, project Apollo
//   t2 "Logout crash" closed, 8 points,  99.99, due 2026-02-15, project Zephyr
//   t3 "Signup form"  open,   5 points,  20.20, due 2026-01-31, project Apollo
//   t4 "Refund"       closed, 2 points, -30.25, due 2026-02-01, project Zephyr
// 10.10 + 20.20 is 30.3 exactly, which adding binary floating-point numbers does not give (30.299999999999997).
function seedTickets(): Cypress.Chainable<Ids> {
  return cy.task<Array<{ organization_id: string }>>('db:populateDgProject', 1).then(([seed]) => {
    const org = seed.organization_id;
    const post = (path: string, body: Record<string, unknown>) =>
      cy.request({ method: 'POST', url: `/api/${path}`, headers: asKey(), body }).then((res) => res.body.id as string);
    const ids = { org } as Ids;
    return post('dg_project', { name: 'Apollo', organization_id: org }).then((apollo) =>
      post('dg_project', { name: 'Zephyr', organization_id: org }).then((zephyr) => {
        const ticket = (title: string, status: string, points: number, amount: string, due: string, project: string) =>
          post('dg_ticket', { title, status, points, amount, is_urgent: false, due_on: `${due}T00:00:00.000Z`, project_id: project, organization_id: org });
        return ticket('Login bug', 'open', 3, '10.10', '2026-01-10', apollo)
          .then((id) => { ids.t1 = id; return ticket('Logout crash', 'closed', 8, '99.99', '2026-02-15', zephyr); })
          .then((id) => { ids.t2 = id; return ticket('Signup form', 'open', 5, '20.20', '2026-01-31', apollo); })
          .then((id) => { ids.t3 = id; return ticket('Refund', 'closed', 2, '-30.25', '2026-02-01', zephyr); })
          .then((id) => { ids.t4 = id; return ids; });
      }),
    );
  });
}

type Single = { kind: 'single'; data: Array<{ label: string; count: number }>; value_field?: string };
type Multi = { kind: 'multi'; categories: string[]; series: Array<{ label: string; data: number[] }>; value_field?: string };

function aggregate(body: Record<string, unknown>, key = TEST_API_KEY) {
  return cy.request({
    method: 'POST',
    url: '/api/dashboard/aggregate',
    headers: asKey(key),
    body: { entity_name: 'dg_ticket', group_by_field: 'status', ...body },
    failOnStatusCode: false,
  });
}

const byLabel = (body: Single) => Object.fromEntries(body.data.map((d) => [d.label, d.count]));

describe('API: a dashboard widget sums a numeric field', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
  });

  it('sums a Decimal column exactly and an Int column, per category', () => {
    seedTickets().then(() => {
      aggregate({ aggregate: 'sum', value_field: 'amount' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        expect(res.body.value_field).to.eq('amount');
        expect(byLabel(res.body as Single)).to.deep.equal({ open: 30.3, closed: 69.74 });
      });
      aggregate({ aggregate: 'sum', value_field: 'points' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        expect(byLabel(res.body as Single)).to.deep.equal({ open: 8, closed: 10 });
      });
      // A count, given or left out, is the number of records and names no value field.
      aggregate({ aggregate: 'count' }).then((res) => {
        expect(byLabel(res.body as Single)).to.deep.equal({ open: 2, closed: 2 });
        expect(res.body).not.to.have.property('value_field');
      });
      aggregate({}).then((res) => expect(byLabel(res.body as Single)).to.deep.equal({ open: 2, closed: 2 }));
    });
  });

  it('sums on the two-field and the time-bucketed paths', () => {
    seedTickets().then(() => {
      const sum = { aggregate: 'sum', value_field: 'amount' };
      aggregate({ ...sum, group_by_field: 'status', series_field: 'project_id' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        const body = res.body as Multi;
        const cell = (category: string, series: string) =>
          body.series.find((s) => s.label === series)!.data[body.categories.indexOf(category)];
        expect(cell('open', 'Apollo')).to.eq(30.3);
        expect(cell('closed', 'Zephyr')).to.eq(69.74);
        expect(cell('closed', 'Apollo')).to.eq(0);
      });
      aggregate({ ...sum, group_by_field: 'due_on', group_by_bucket: 'month' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        expect((res.body as Single).data).to.deep.equal([{ label: '2026-01', count: 30.3 }, { label: '2026-02', count: 69.74 }]);
      });
      aggregate({ ...sum, group_by_field: 'due_on', group_by_bucket: 'month', series_field: 'status' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        const body = res.body as Multi;
        expect(body.categories).to.deep.equal(['2026-01', '2026-02']);
        expect(body.series.find((s) => s.label === 'open')!.data).to.deep.equal([30.3, 0]);
        expect(body.series.find((s) => s.label === 'closed')!.data).to.deep.equal([0, 69.74]);
      });
      // The REST response returns a negative sum as it is; only a pie chart or a normalized stack refuses to draw it.
      aggregate({ ...sum, group_by_field: 'project_id', filter_conditions: [{ field: 'title', value: 'Refund' }] }).then((res) => {
        expect(byLabel(res.body as Single)).to.deep.equal({ Zephyr: -30.25 });
      });
    });
  });

  // Security: invalid input. The aggregate route is not a per-entity operation of the security matrix
  // (code_generator/security_matrix.yaml), so its cases are covered here by name.
  it('refuses an aggregate or value field that does not fit, naming the problem', () => {
    seedTickets().then(() => {
      const refused = (body: Record<string, unknown>, code: string, setting: string, params: Record<string, string> = {}) =>
        aggregate(body).then((res) => {
          expect(res.status, JSON.stringify(res.body)).to.eq(400);
          expect(res.body).to.deep.include({ code, setting });
          expect(res.body.params).to.deep.include(params);
        });
      refused({ aggregate: 'avg', value_field: 'amount' }, 'unknownAggregate', 'aggregate', { value: 'avg', allowed: 'count, sum' });
      refused({ aggregate: 7 }, 'unknownAggregate', 'aggregate', { value: '7' });
      refused({ aggregate: 'sum' }, 'valueFieldRequired', 'value_field');
      // Text, an enum, a foreign key, a dotted path and an unknown name cannot be summed.
      for (const field of ['title', 'status', 'project_id', 'project.name', 'secret_column']) {
        refused({ aggregate: 'sum', value_field: field }, 'unknownField', 'value_field', { field });
      }
      refused({ aggregate: 'count', value_field: 'amount' }, 'valueFieldNeedsSum', 'value_field', { field: 'amount' });
    });
  });

  // Security: permission denied (403).
  it('refuses a caller without read permission on the data source', () => {
    seedTickets().then((ids) => {
      cy.task<string>('db:createApiUserWithPermission', {
        entityName: 'dg_project', flags: { read: true }, label: 'nosum', organizationId: ids.org,
      }).then((key) => {
        aggregate({ aggregate: 'sum', value_field: 'amount' }, key).its('status').should('eq', 403);
      });
    });
  });

  // Security: another organization. The aggregate scopes rather than refuses: the row is not added up.
  it('never adds up a record of another organization', () => {
    seedTickets().then((ids) => {
      cy.task('db:createCrossOrgScenario', { entityName: 'dg_ticket', entityId: ids.t2 }).then(() => {
        aggregate({ aggregate: 'sum', value_field: 'amount' }).then((res) => {
          expect(res.status, JSON.stringify(res.body)).to.eq(200);
          expect(byLabel(res.body as Single)).to.deep.equal({ open: 30.3, closed: -30.25 });
        });
      });
    });
  });
});

describe('API: a dashboard stores what its widgets add up', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
  });

  const widget = (measure: Record<string, unknown>) => ({
    name: 'Amount by status',
    entity_name: 'dg_ticket',
    group_by_field: 'status',
    chart_type: 'column',
    timezone: 'utc',
    order: 0,
    ...measure,
  });

  it('keeps the aggregate and value field as saved, and counts by default', () => {
    cy.request({
      method: 'POST',
      url: '/api/dashboard',
      headers: asKey(),
      body: { name: 'Board', widgets: [widget({ aggregate: 'sum', value_field: 'amount' }), widget({})] },
    })
      .then((res) => cy.request({ url: `/api/dashboard/${res.body.id}`, headers: asKey() }))
      .then((res) => {
        const measures = (res.body.widgets as Array<{ aggregate: string; value_field: string | null }>)
          .map((w) => `${w.aggregate}:${w.value_field ?? ''}`);
        expect(measures).to.have.members(['sum:amount', 'count:']);
      });
  });

  // Security: invalid input on the save path, proved by re-reading the stored dashboard.
  it('refuses a widget whose aggregate or value field does not fit, and leaves the stored dashboard unchanged', () => {
    cy.request({
      method: 'POST',
      url: '/api/dashboard',
      headers: asKey(),
      body: { name: 'Board', widgets: [widget({ aggregate: 'sum', value_field: 'points' })] },
    }).then((created) => {
      const id = created.body.id as string;
      const put = (measure: Record<string, unknown>, status: number, messageKey?: string) =>
        cy.request({
          method: 'PUT',
          url: `/api/dashboard/${id}`,
          headers: asKey(),
          body: { name: 'Changed', widgets: [widget(measure)] },
          failOnStatusCode: false,
        }).then((res) => {
          expect(res.status, JSON.stringify(res.body)).to.eq(status);
          if (messageKey) expect(res.body).to.deep.include({ code: 'VALIDATION', field: 'widgets', messageKey });
        });
      put({ aggregate: 'sum' }, 422, 'DashboardWidgetProblem.valueFieldRequired');
      put({ aggregate: 'sum', value_field: 'title' }, 422, 'DashboardWidgetProblem.unknownField');
      put({ aggregate: 'count', value_field: 'amount' }, 422, 'DashboardWidgetProblem.valueFieldNeedsSum');
      cy.request({ url: `/api/dashboard/${id}`, headers: asKey() }).then((res) => {
        expect(res.body.name).to.eq('Board');
        expect(res.body.widgets).to.have.length(1);
        expect(res.body.widgets[0]).to.deep.include({ aggregate: 'sum', value_field: 'points' });
      });
    });
  });
});
