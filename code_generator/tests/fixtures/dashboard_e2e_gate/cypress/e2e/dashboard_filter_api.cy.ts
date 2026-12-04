// Hand-written -- not part of the generated entity test set.
// A dashboard widget's filter (Issue #907) through POST /api/dashboard/aggregate and the dashboard REST routes, on
// dg_ticket: one condition per kind the entity list filters (text, enum, foreign key by label, number, decimal, date,
// yes/no), several conditions together, the refusals of a value / operator / field / shape that does not fit, and the
// former `filter` / `conditions` fields. Also the foreign-key labels whose labelField runs through a relation
// (dg_ticket.milestone_id -> project.name, Issue #1450), filtering and sorting by them in the widget and the entity
// list (Issue #1459), and that a filter never reaches past the caller's permission or organization. Last, the foreign
// keys labelled by a list labelField (Issue #1464): dg_ticket.release_id ([name, shipped_at]) and
// dg_milestone.release_id ([project.name, number]), filtered and sorted in the entity list and the widget, and drawn as
// dashboard categories.
import { TEST_API_KEY } from '../../support/test-credentials';

const asKey = (key = TEST_API_KEY) => ({ 'X-API-Key': key });

type Ids = {
  org: string; apollo: string; zephyr: string; r1: string; r2: string; m1: string; m2: string; t1: string; t2: string; t3: string;
};

// Two releases, both of project Apollo (Issue #1464). Shipped at noon UTC, so the day the label shows is the same in
// any server time zone from UTC-11 to UTC+11:
//   r1 "Regression" shipped 2026-11-27, number 3
//   r2 "Smoke"      shipped 2026-12-05, number 12
// Three tickets:
//   t1 "Login bug"    open,   3 points, 10.50, urgent,   due 2026-01-10, project Apollo, milestone M1 (Apollo), release r1
//   t2 "Logout crash" closed, 8 points, 99.99, not urgent, due 2026-02-15, project Zephyr, milestone M2 (Zephyr), release r2
//   t3 "Signup form"  open,   5 points, 20.00, not urgent, due 2026-01-31, project Apollo, no milestone, no release
// Milestone M1 is of release r1 (label "Apollo 3"), M2 of release r2 ("Apollo 12").
function seedTickets(): Cypress.Chainable<Ids> {
  return cy.task<Array<{ id: string; organization_id: string }>>('db:populateDgProject', 1).then(([seedProject]) => {
    const org = seedProject.organization_id;
    const post = (path: string, body: Record<string, unknown>) =>
      cy.request({ method: 'POST', url: `/api/${path}`, headers: asKey(), body }).then((res) => res.body.id as string);
    const ids = { org } as Ids;
    return post('dg_project', { name: 'Apollo', organization_id: org })
      .then((id) => { ids.apollo = id; return post('dg_project', { name: 'Zephyr', organization_id: org }); })
      .then((id) => {
        ids.zephyr = id;
        return post('dg_release', {
          name: 'Regression', shipped_at: '2026-11-27T12:00:00.000Z', number: 3, project_id: ids.apollo, organization_id: org,
        });
      })
      .then((id) => {
        ids.r1 = id;
        return post('dg_release', {
          name: 'Smoke', shipped_at: '2026-12-05T12:00:00.000Z', number: 12, project_id: ids.apollo, organization_id: org,
        });
      })
      .then((id) => {
        ids.r2 = id;
        return post('dg_milestone', { title: 'M1', project_id: ids.apollo, release_id: ids.r1, organization_id: org });
      })
      .then((id) => {
        ids.m1 = id;
        return post('dg_milestone', { title: 'M2', project_id: ids.zephyr, release_id: ids.r2, organization_id: org });
      })
      .then((id) => {
        ids.m2 = id;
        return post('dg_ticket', {
          title: 'Login bug', status: 'open', points: 3, amount: '10.50', is_urgent: true, due_on: '2026-01-10T00:00:00.000Z',
          project_id: ids.apollo, milestone_id: ids.m1, release_id: ids.r1, organization_id: org,
        });
      })
      .then((id) => {
        ids.t1 = id;
        return post('dg_ticket', {
          title: 'Logout crash', status: 'closed', points: 8, amount: '99.99', is_urgent: false, due_on: '2026-02-15T00:00:00.000Z',
          project_id: ids.zephyr, milestone_id: ids.m2, release_id: ids.r2, organization_id: org,
        });
      })
      .then((id) => {
        ids.t2 = id;
        return post('dg_ticket', {
          title: 'Signup form', status: 'open', points: 5, amount: '20.00', is_urgent: false, due_on: '2026-01-31T00:00:00.000Z',
          project_id: ids.apollo, organization_id: org,
        });
      })
      .then((id) => { ids.t3 = id; return ids; });
  });
}

type Single = { kind: 'single'; data: Array<{ label: string; count: number }> };

function aggregate(body: Record<string, unknown>, key = TEST_API_KEY) {
  return cy.request({
    method: 'POST',
    url: '/api/dashboard/aggregate',
    headers: asKey(key),
    body: { entity_name: 'dg_ticket', group_by_field: 'status', ...body },
    failOnStatusCode: false,
  });
}

/** How many tickets the conditions let through (the sum over the status categories). */
function countWith(filterConditions: unknown[]) {
  return aggregate({ filter_conditions: filterConditions }).then((res) => {
    expect(res.status, JSON.stringify(res.body)).to.eq(200);
    return (res.body as Single).data.reduce((sum, d) => sum + d.count, 0);
  });
}

describe('API: dashboard widget filter conditions', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
  });

  it('filters by each kind the entity list filters, converted by the list filter code', () => {
    seedTickets().then(() => {
      countWith([]).should('eq', 3);
      // Text: case-insensitive contains.
      countWith([{ field: 'title', value: 'LOG' }]).should('eq', 2);
      countWith([{ field: 'title', operator: 'equals', value: 'login bug' }]).should('eq', 1);
      // Enum.
      countWith([{ field: 'status', value: 'closed' }]).should('eq', 1);
      countWith([{ field: 'status', operator: 'isAnyOf', value: ['open', 'blocked'] }]).should('eq', 2);
      // Foreign key by the referenced record's label.
      countWith([{ field: 'project', value: 'apol' }]).should('eq', 2);
      // Issue #1459: a labelField through a relation (milestone -> project.name); a ticket without one never matches.
      countWith([{ field: 'milestone', value: 'zeph' }]).should('eq', 1);
      countWith([{ field: 'milestone', value: 'apol' }]).should('eq', 1);
      // Creator / updater by the user's name.
      countWith([{ field: 'creator', value: 'test user' }]).should('eq', 3);
      countWith([{ field: 'updater', value: 'nobody' }]).should('eq', 0);
      // Number and decimal, as text the way the list's query parameters arrive.
      countWith([{ field: 'points', operator: '>=', value: '5' }]).should('eq', 2);
      countWith([{ field: 'points', value: '3' }]).should('eq', 1);
      countWith([{ field: 'amount', operator: '<', value: '50' }]).should('eq', 2);
      // Date: a day range (the widget editor's From / To).
      countWith([
        { field: 'due_on', operator: 'onOrAfter', value: '2026-01-01' },
        { field: 'due_on', operator: 'before', value: '2026-02-01' },
      ]).should('eq', 2);
      // Yes / no.
      countWith([{ field: 'is_urgent', value: 'true' }]).should('eq', 1);
      countWith([{ field: 'is_urgent', value: false }]).should('eq', 2);
      // Several conditions are ANDed.
      countWith([{ field: 'project', value: 'Apollo' }, { field: 'is_urgent', value: 'false' }]).should('eq', 1);
    });
  });

  it('counts a migrated single-value filter (operator equals) like the former exact match', () => {
    seedTickets().then((ids) => {
      countWith([{ field: 'project_id', operator: 'equals', value: ids.zephyr }]).should('eq', 1);
      countWith([{ field: 'status', operator: 'equals', value: 'open' }]).should('eq', 2);
    });
  });

  // Security: invalid input. The aggregate route is not a per-entity operation of the security matrix
  // (code_generator/security_matrix.yaml), so its cases are covered here by name.
  it('refuses a condition that does not fit, naming the problem, instead of failing in the database', () => {
    seedTickets().then(() => {
      const refused = (filterConditions: unknown, code: string, params: Record<string, string> = {}) =>
        aggregate({ filter_conditions: filterConditions }).then((res) => {
          expect(res.status).to.eq(400);
          expect(res.body).to.deep.include({ code, setting: 'filter_conditions' });
          expect(res.body.params).to.deep.include(params);
        });
      refused([{ field: 'points', value: 'many' }], 'invalidFilterValue', { field: 'points', kind: 'number', value: 'many' });
      refused([{ field: 'due_on', operator: 'before', value: 'soon' }], 'invalidFilterValue', { field: 'due_on' });
      refused([{ field: 'status', value: 'archived' }], 'invalidFilterValue', { field: 'status' });
      refused([{ field: 'is_urgent', value: 'yes' }], 'invalidFilterValue', { field: 'is_urgent' });
      refused([{ field: 'is_urgent', operator: '>', value: 'true' }], 'invalidFilterOperator', { field: 'is_urgent', operator: '>' });
      refused([{ field: 'secret_column', value: 'x' }], 'unknownField', { field: 'secret_column' });
      // A dotted path or an inherited property name is not a field.
      refused([{ field: 'project.name', value: 'x' }], 'unknownField');
      refused([{ field: 'constructor', value: 'x' }], 'unknownField');
      refused({ field: 'status', value: 'open' }, 'malformedFilter');
      refused([{ field: 'title', value: { contains: 'x' } }], 'malformedFilter');
    });
  });

  it('refuses the former filter and conditions fields, naming filter_conditions', () => {
    aggregate({ filter: { field: 'status', value: 'open' } }).then((res) => {
      expect(res.status).to.eq(400);
      expect(res.body.error).to.contain('filter_conditions');
    });
    aggregate({ conditions: [{ field: 'status', operator: 'equals', values: ['open'] }] }).its('status').should('eq', 400);
  });

  // Security: permission denied (403).
  it('refuses a caller without read permission on the data source, whatever the filter', () => {
    seedTickets().then((ids) => {
      cy.task<string>('db:createApiUserWithPermission', {
        entityName: 'dg_project', flags: { read: true }, label: 'noticket', organizationId: ids.org,
      }).then((key) => {
        aggregate({ filter_conditions: [{ field: 'title', value: 'Login' }] }, key).its('status').should('eq', 403);
      });
    });
  });

  // Security: another organization. The aggregate scopes rather than refuses: the row is simply not counted.
  it('never counts a record of another organization, even when a condition names it', () => {
    seedTickets().then((ids) => {
      cy.task('db:createCrossOrgScenario', { entityName: 'dg_ticket', entityId: ids.t2 }).then(() => {
        countWith([]).should('eq', 2);
        countWith([{ field: 'title', value: 'Logout crash' }]).should('eq', 0);
        countWith([{ field: 'project', value: 'Zephyr' }]).should('eq', 0);
      });
    });
  });

  // Issue #1450: the labelField of milestone_id is project.name, read through the milestone's project.
  it('labels a foreign key whose labelField runs through a relation, as group-by and as series', () => {
    seedTickets().then(() => {
      aggregate({ group_by_field: 'milestone_id' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        const labels = Object.fromEntries((res.body as Single).data.map((d) => [d.label, d.count]));
        expect(labels).to.deep.equal({ Apollo: 1, Zephyr: 1, '(unspecified)': 1 });
      });
      aggregate({ group_by_field: 'status', series_field: 'milestone_id' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        const series = (res.body.series as Array<{ label: string }>).map((s) => s.label).sort();
        expect(series).to.deep.equal(['(unspecified)', 'Apollo', 'Zephyr']);
      });
      aggregate({ group_by_field: 'due_on', series_field: 'milestone_id', group_by_bucket: 'month' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        expect(res.body.categories).to.deep.equal(['2026-01', '2026-02']);
        const apollo = (res.body.series as Array<{ label: string; data: number[] }>).find((s) => s.label === 'Apollo');
        expect(apollo?.data).to.deep.equal([1, 0]);
      });
    });
  });

  // Issue #1459: the entity list (REST) filters and sorts that foreign key by project.name too, and by creator.
  it('filters and sorts the entity list by a labelField that runs through a relation, and by creator', () => {
    seedTickets().then(() => {
      const titles = (query: string) =>
        cy.request({ url: `/api/dg_ticket?${query}`, headers: asKey() }).then((res) => {
          expect(res.status, JSON.stringify(res.body)).to.eq(200);
          return (res.body.rows as Array<{ title: string }>).map((r) => r.title);
        });
      titles('f.milestone=ZEPH').should('deep.equal', ['Logout crash']);
      titles('f.milestone=apol&f.project=apol').should('deep.equal', ['Login bug']);
      // A ticket without a milestone sorts with a null label; only the order of the other two is asserted.
      const order = (rows: string[]) => rows.filter((t) => t !== 'Signup form');
      titles('sort=milestone:asc').then((rows) => expect(order(rows)).to.deep.equal(['Login bug', 'Logout crash']));
      titles('sort=milestone:desc').then((rows) => expect(order(rows)).to.deep.equal(['Logout crash', 'Login bug']));
      titles('f.creator=test%20user&sort=title:asc').should('deep.equal', ['Login bug', 'Logout crash', 'Signup form']);
      titles('f.updater=nobody').should('deep.equal', []);
    });
  });
});

// Issue #1464: a foreign key labelled by a list labelField. A filter value matches the label as shown: every word must
// match some part (a text part by a substring, a date-time part by a day / month / year, a number part by an equal
// number); a sort orders by the parts in turn, each by its stored value.
describe('API: foreign keys labelled by a list labelField', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
  });

  const rowsOf = (entity: string, field: string, query: string) =>
    cy.request({ url: `/api/${entity}?${query}`, headers: asKey(), failOnStatusCode: false }).then((res) => {
      expect(res.status, JSON.stringify(res.body)).to.eq(200);
      return (res.body.rows as Array<Record<string, string>>).map((r) => r[field]);
    });

  it('filters and sorts the ticket list by [name, shipped_at]', () => {
    seedTickets().then(() => {
      const titles = (query: string) => rowsOf('dg_ticket', 'title', query);
      titles('f.release=regr').should('deep.equal', ['Login bug']);
      titles('f.release=2026-12').should('deep.equal', ['Logout crash']);
      titles(`f.release=${encodeURIComponent('regression 2026-11-27')}&sort=title:asc`).should('deep.equal', ['Login bug']);
      // Both words must match: the name of one release and the month of the other match no ticket.
      titles(`f.release=${encodeURIComponent('regression 2026-12')}`).should('deep.equal', []);
      titles('f.release=2026&sort=title:asc').should('deep.equal', ['Login bug', 'Logout crash']);
      // A word no part can match is not dropped: it matches no row.
      titles(`f.release=${encodeURIComponent('smoke nothing')}`).should('deep.equal', []);
      // A ticket without a release sorts with a null label; only the order of the other two is asserted.
      const order = (rows: string[]) => rows.filter((t) => t !== 'Signup form');
      titles('sort=release:asc').then((rows) => expect(order(rows)).to.deep.equal(['Login bug', 'Logout crash']));
      titles('sort=release:desc').then((rows) => expect(order(rows)).to.deep.equal(['Logout crash', 'Login bug']));
    });
  });

  it('filters and sorts the milestone list by [project.name, number], the number numerically', () => {
    seedTickets().then(() => {
      const milestones = (query: string) => rowsOf('dg_milestone', 'title', query);
      milestones('f.release=apol&sort=title:asc').should('deep.equal', ['M1', 'M2']);
      // A number part matches an equal number only: "1" is neither 3 nor 12.
      milestones('f.release=12').should('deep.equal', ['M2']);
      milestones('f.release=1').should('deep.equal', []);
      milestones(`f.release=${encodeURIComponent('apollo 3')}`).should('deep.equal', ['M1']);
      milestones(`f.release=${encodeURIComponent('zephyr 3')}`).should('deep.equal', []);
      // "Apollo 3" before "Apollo 12": the number part sorts as a number, not as text.
      milestones('sort=release:asc').should('deep.equal', ['M1', 'M2']);
      milestones('sort=release:desc').should('deep.equal', ['M2', 'M1']);
    });
  });

  it('filters a widget by the list labelField the same way', () => {
    seedTickets().then(() => {
      countWith([{ field: 'release', value: 'smoke 2026-12' }]).should('eq', 1);
      countWith([{ field: 'release', value: 'regression 2026-12' }]).should('eq', 0);
      countWith([{ field: 'release', operator: 'contains', value: '2026' }]).should('eq', 2);
    });
  });

  it('labels the categories and series by the composed label, as the list shows it', () => {
    seedTickets().then(() => {
      const shown = (name: string, day: string) => new RegExp(`^${name} ${day} \\d{2}:\\d{2}$`);
      aggregate({ group_by_field: 'release_id' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        const data = (res.body as Single).data;
        expect(data).to.have.length(3);
        expect(data.find((d) => shown('Regression', '2026-11-27').test(d.label))?.count).to.eq(1);
        expect(data.find((d) => shown('Smoke', '2026-12-05').test(d.label))?.count).to.eq(1);
        expect(data.find((d) => d.label === '(unspecified)')?.count).to.eq(1);
      });
      aggregate({ group_by_field: 'status', series_field: 'release_id' }).then((res) => {
        expect(res.status, JSON.stringify(res.body)).to.eq(200);
        const labels = (res.body.series as Array<{ label: string }>).map((s) => s.label);
        expect(labels.some((l) => shown('Smoke', '2026-12-05').test(l))).to.eq(true);
      });
    });
  });
});

describe('API: a dashboard stores its widgets filter conditions', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
    cy.task('db:grantAllPermissions');
  });

  const widget = (filterConditions?: unknown) => ({
    name: 'Open Apollo tickets',
    entity_name: 'dg_ticket',
    group_by_field: 'status',
    chart_type: 'pie',
    timezone: 'utc',
    order: 0,
    ...(filterConditions === undefined ? {} : { filter_conditions: filterConditions }),
  });
  const conditions = [{ field: 'project', value: 'Apollo' }, { field: 'status', value: 'open' }];

  it('keeps the conditions as saved, and an empty list when none is sent', () => {
    cy.request({ method: 'POST', url: '/api/dashboard', headers: asKey(), body: { name: 'Board', widgets: [widget(conditions), widget()] } })
      .then((res) => cy.request({ url: `/api/dashboard/${res.body.id}`, headers: asKey() }))
      .then((res) => {
        const byOrder = res.body.widgets as Array<{ filter_conditions: unknown }>;
        expect(byOrder.map((w) => w.filter_conditions)).to.deep.include.members([conditions, []]);
      });
  });

  // Security: invalid input on the save path, proved by re-reading the stored dashboard.
  it('refuses a widget whose conditions do not fit, and leaves the stored dashboard unchanged', () => {
    cy.request({ method: 'POST', url: '/api/dashboard', headers: asKey(), body: { name: 'Board', widgets: [widget(conditions)] } }).then((created) => {
      const id = created.body.id as string;
      const put = (filterConditions: unknown, messageKey: string) =>
        cy.request({
          method: 'PUT',
          url: `/api/dashboard/${id}`,
          headers: asKey(),
          body: { name: 'Changed', widgets: [widget(filterConditions)] },
          failOnStatusCode: false,
        }).then((res) => {
          expect(res.status).to.eq(422);
          expect(res.body).to.deep.include({ code: 'VALIDATION', field: 'widgets', messageKey });
        });
      put(null, 'DashboardWidgetProblem.malformedFilter');
      put('status=open', 'DashboardWidgetProblem.malformedFilter');
      put([{ field: 'points', value: 'many' }], 'DashboardWidgetProblem.invalidFilterValue');
      put([{ field: 'nope', value: 'x' }], 'DashboardWidgetProblem.unknownField');
      cy.request({ url: `/api/dashboard/${id}`, headers: asKey() }).then((res) => {
        expect(res.body.name).to.eq('Board');
        expect(res.body.widgets).to.have.length(1);
        expect(res.body.widgets[0].filter_conditions).to.deep.equal(conditions);
      });
    });
  });
});
