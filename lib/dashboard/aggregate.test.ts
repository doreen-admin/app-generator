import { describe, it, expect, beforeEach, vi } from 'vitest';
import dayjs from 'dayjs';

const m = vi.hoisted(() => ({
  ticketGroupBy: vi.fn(),
  ticketFindMany: vi.fn(),
  userFindMany: vi.fn(),
  getModelPermissions: vi.fn(),
  getAssociatedOrganizations: vi.fn(),
  trySelfOnlyAdminBypass: vi.fn(),
  snapshotFindMany: vi.fn(),
}));

vi.mock('@/lib/prisma', () => ({
  default: {
    ticket: { groupBy: m.ticketGroupBy, findMany: m.ticketFindMany },
    user: { findMany: m.userFindMany },
    progress_snapshot: { findMany: m.snapshotFindMany },
  },
}));
vi.mock('@/lib/authz', () => ({
  getSessionUserIdOrThrow: async () => 'session-user',
  getModelPermissions: m.getModelPermissions,
}));
vi.mock('@/lib/api-auth', () => ({
  ApiError: class ApiError extends Error {
    constructor(public status: number, message: string) {
      super(message);
    }
  },
}));
vi.mock('@/lib/organization/associated_internal', () => ({
  getAssociatedOrganizations: m.getAssociatedOrganizations,
}));
vi.mock('@/lib/self_only', () => ({ trySelfOnlyAdminBypass: m.trySelfOnlyAdminBypass }));
vi.mock('./catalog', () => {
  const fields = [
    { name: 'assignee_id', label: 'Assignee', kind: 'fk', fk_target: 'user', fk_label_parts: [{ path: 'name', kind: 'string' }] },
    { name: 'status', label: 'Status', kind: 'enum', enum_values: ['open', 'closed'] },
    { name: 'opened_at', label: 'Opened at', kind: 'datetime', datetime_format: 'date-time' },
    { name: 'is_urgent', label: 'Urgent', kind: 'boolean' },
    // A labelField through a relation (Issue #1450), one and two levels deep.
    { name: 'snapshot_id', label: 'Snapshot', kind: 'fk', fk_target: 'progress_snapshot', fk_label_parts: [{ path: 'test_plan.name', kind: 'string' }] },
    { name: 'run_id', label: 'Run', kind: 'fk', fk_target: 'progress_snapshot', fk_label_parts: [{ path: 'plan_case.case_version.title', kind: 'string' }] },
    // A list labelField (Issue #1464): the parts are composed as the list composes them.
    {
      name: 'capture_id', label: 'Capture', kind: 'fk', fk_target: 'progress_snapshot',
      fk_label_parts: [{ path: 'test_plan.name', kind: 'string' }, { path: 'captured_at', kind: 'date-time' }],
    },
    {
      name: 'seq_id', label: 'Seq', kind: 'fk', fk_target: 'progress_snapshot',
      fk_label_parts: [{ path: 'test_plan.name', kind: 'string' }, { path: 'test_plan.code', kind: 'string' }, { path: 'seq', kind: 'integer' }],
    },
    {
      name: 'state_id', label: 'State', kind: 'fk', fk_target: 'progress_snapshot',
      fk_label_parts: [
        { path: 'state', kind: 'enum', members: ['draft', 'final'] },
        { path: 'tier', kind: 'integer', labels: ['free', 'pro'] },
        { path: 'note', kind: 'string' },
      ],
    },
  ];
  // The list's buildFilter inputs, as dashboard_filter_spec generates them.
  const filter = {
    fields: [],
    allowed: ['id', 'title', 'status', 'points', 'amount', 'is_urgent', 'opened_at', 'assignee_id', 'creator_id'],
    kinds: {
      id: 'string', title: 'string', status: 'enum', points: 'number', amount: 'decimal', is_urgent: 'boolean',
      opened_at: 'date', assignee_id: 'string', creator_id: 'string',
    },
    relations: { assignee: { field: 'name' }, creator: { field: 'name' }, updater: { field: 'name' } },
    enum_members: { status: ['open', 'closed'] },
    decimal_scales: { amount: 2 },
  };
  // What a sum may add up (Issue #1473): an integer and a Decimal column.
  const value_fields = [
    { name: 'points', label: 'Points', kind: 'number' },
    { name: 'amount', label: 'Amount', kind: 'decimal' },
  ];
  const entity = { name: 'ticket', label: 'Ticket', groupable_fields: fields, value_fields, filter };
  return {
    DASHBOARDABLE_ENTITIES: [entity],
    findDashboardEntity: (n: string) => (n === 'ticket' ? entity : undefined),
    findDashboardField: (n: string, f: string) => (n === 'ticket' ? fields.find((x) => x.name === f) : undefined),
  };
});
vi.mock('./access-scope', () => {
  const none = {
    should_filter_by_org: false, org_relationship_optional: false, has_assignee_id: false,
    is_self_only: false, self_only_admin_bypass: false, filter_values: {},
  };
  return {
    DASHBOARD_ACCESS_SCOPES: {
      ticket: { ...none, should_filter_by_org: true, has_assignee_id: true },
      selfonly_ticket: { ...none, is_self_only: true },
      user: { ...none, should_filter_by_org: true },
      progress_snapshot: none,
    },
  };
});

import { aggregateForWidget } from './aggregate';
import { aggregateForWidgetCore } from './aggregate-core';
import { WidgetProblemError } from './widget-problem';

const flags = (read: boolean) => ({ create: false, read, update: false, delete: false, import: false });
function perms(opts: { general?: boolean; creator?: boolean; assignee?: boolean }) {
  const general = flags(!!opts.general);
  return {
    permissions: {
      ...general,
      read: !!(opts.general || opts.creator || opts.assignee),
      general,
      creator: opts.creator ? flags(true) : null,
      assignee: opts.assignee ? flags(true) : null,
    },
    userId: 'u',
  };
}

// The same behavior must hold on both entry points: the Server Action (session user) and the REST
// route's core call (API-key user).
const entryPoints = [
  {
    name: 'Server Action',
    actor: 'session-user',
    // The action reports a refused read as a typed problem (not a thrown error); unwrap it so the shared
    // cases below read the same on both entry points.
    call: async (...args: Parameters<typeof aggregateForWidget>) => {
      const result = await aggregateForWidget(...args);
      if (!result.ok) throw new Error(`${result.problem.code}:${result.problem.params.entity}`);
      return result.output;
    },
    denied: /noPermission:ticket/,
  },
  {
    name: 'REST core',
    actor: 'api-user',
    denied: /Access denied: ticket\.read/,
    call: (...args: Parameters<typeof aggregateForWidget>) => aggregateForWidgetCore('api-user', ...args),
  },
];

beforeEach(() => {
  Object.values(m).forEach((f) => f.mockReset());
  m.getModelPermissions.mockResolvedValue(perms({ general: true }));
  m.getAssociatedOrganizations.mockResolvedValue([{ id: 'org-a' }]);
  m.trySelfOnlyAdminBypass.mockResolvedValue(false);
  m.ticketGroupBy.mockResolvedValue([]);
  m.ticketFindMany.mockResolvedValue([]);
  m.userFindMany.mockResolvedValue([]);
  m.snapshotFindMany.mockResolvedValue([]);
});

describe.each(entryPoints)('dashboard aggregate via $name', ({ actor, call, denied }) => {
  it('refuses a role without read permission on the entity', async () => {
    m.getModelPermissions.mockResolvedValue(perms({}));
    await expect(call('ticket', 'status')).rejects.toThrow(denied);
    expect(m.getModelPermissions).toHaveBeenCalledWith('ticket', actor);
    expect(m.ticketGroupBy).not.toHaveBeenCalled();
  });

  it('limits a single group-by to the viewer organizations (cross-organization isolation)', async () => {
    await call('ticket', 'status');
    expect(m.getAssociatedOrganizations).toHaveBeenCalledWith(actor);
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({ organization_id: { in: ['org-a'] } });
  });

  it('combines the organization scope with widget conditions on a single group-by', async () => {
    await call('ticket', 'status', undefined, [{ field: 'status', value: 'open' }]);
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({
      AND: [{ organization_id: { in: ['org-a'] } }, { status: 'open' }],
    });
  });

  it('applies the filter conditions to a bucketed query', async () => {
    await call('ticket', 'opened_at', undefined, [{ field: 'points', operator: '>', value: '3' }], 'month');
    expect(m.ticketFindMany.mock.calls[0][0].where).toEqual({
      AND: [{ organization_id: { in: ['org-a'] } }, { points: { gt: 3 } }],
    });
  });

  it('limits a two-field group-by to the viewer organizations', async () => {
    await call('ticket', 'status', 'assignee_id');
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({ organization_id: { in: ['org-a'] } });
  });

  it('limits a bucketed single query to the viewer organizations', async () => {
    await call('ticket', 'opened_at', undefined, undefined, 'month');
    expect(m.ticketFindMany.mock.calls[0][0].where).toEqual({ organization_id: { in: ['org-a'] } });
  });

  it('limits a bucketed two-field query to the viewer organizations', async () => {
    await call('ticket', 'opened_at', 'status', undefined, 'month');
    expect(m.ticketFindMany.mock.calls[0][0].where).toEqual({ organization_id: { in: ['org-a'] } });
  });

  it('restricts a creator-only reader to their own rows', async () => {
    m.getModelPermissions.mockResolvedValue(perms({ creator: true }));
    await call('ticket', 'status');
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({
      AND: [{ organization_id: { in: ['org-a'] } }, { OR: [{ creator_id: actor }] }],
    });
  });

  it('looks up FK labels through the target entity organization scope', async () => {
    m.ticketGroupBy.mockResolvedValue([{ assignee_id: 'u1', _count: { id: 2 } }]);
    m.userFindMany.mockResolvedValue([{ id: 'u1', name: 'Alice' }]);
    const out = await call('ticket', 'assignee_id');
    expect(m.userFindMany.mock.calls[0][0].where).toEqual({
      AND: [{ organization_id: { in: ['org-a'] } }, { id: { in: ['u1'] } }],
    });
    expect(out).toEqual({ kind: 'single', data: [{ label: 'Alice', count: 2 }] });
  });

  it('shows no label for an FK target the viewer cannot read', async () => {
    m.getModelPermissions.mockImplementation(async (model: string) =>
      model === 'user' ? perms({}) : perms({ general: true }),
    );
    m.ticketGroupBy.mockResolvedValue([{ assignee_id: 'u1', _count: { id: 2 } }]);
    const out = await call('ticket', 'assignee_id');
    expect(m.userFindMany).not.toHaveBeenCalled();
    expect(out).toEqual({ kind: 'single', data: [{ label: '(unknown)', count: 2 }] });
  });

  it('applies the target scope to FK labels of a two-field group-by', async () => {
    m.ticketGroupBy.mockResolvedValue([{ status: 0, assignee_id: 'u1', _count: { id: 1 } }]);
    await call('ticket', 'status', 'assignee_id');
    expect(m.userFindMany.mock.calls[0][0].where).toEqual({
      AND: [{ organization_id: { in: ['org-a'] } }, { id: { in: ['u1'] } }],
    });
  });
});

describe('x-self-only and x-filter-values scope', () => {
  async function withScope(scope: Record<string, unknown>) {
    vi.resetModules();
    vi.doMock('./access-scope', () => ({ DASHBOARD_ACCESS_SCOPES: { ticket: scope } }));
    return (await import('./aggregate-core')).aggregateForWidgetCore;
  }
  const base = {
    should_filter_by_org: false, org_relationship_optional: false, has_assignee_id: false,
    is_self_only: false, self_only_admin_bypass: false, filter_values: {},
  };

  it('x-self-only keeps rows to the viewer even with general read permission', async () => {
    const core = await withScope({ ...base, is_self_only: true });
    await core('api-user', 'ticket', 'status');
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({ creator_id: 'api-user' });
  });

  it('x-filter-values is ANDed with the widget conditions', async () => {
    const core = await withScope({ ...base, filter_values: { status: [0, 1] } });
    await core('api-user', 'ticket', 'status', undefined, [{ field: 'status', value: 'open' }]);
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({
      AND: [{ status: { in: [0, 1] } }, { status: 'open' }],
    });
  });

  it('refuses an entity with no recorded scope facts', async () => {
    vi.resetModules();
    vi.doMock('./access-scope', () => ({ DASHBOARD_ACCESS_SCOPES: {} }));
    const { aggregateForWidgetCore: core } = await import('./aggregate-core');
    await core('api-user', 'ticket', 'status');
    expect(m.ticketGroupBy.mock.calls[0][0].where).toEqual({ id: '__no_access__' });
  });
});

// Each kind of condition goes through the entity list's buildFilter, so the Prisma clause is the list's own.
describe('filter conditions', () => {
  const whereOf = async (conditions: unknown[]) => {
    await aggregateForWidgetCore('api-user', 'ticket', 'status', undefined, conditions);
    return m.ticketGroupBy.mock.calls[0][0].where.AND.slice(1);
  };

  it.each([
    ['text (contains, case-insensitive)', { field: 'title', value: 'Bug' }, { title: { contains: 'Bug', mode: 'insensitive' } }],
    ['text equals', { field: 'title', operator: 'equals', value: 'Bug' }, { title: { equals: 'Bug', mode: 'insensitive' } }],
    ['enum', { field: 'status', value: 'closed' }, { status: 'closed' }],
    ['enum isAnyOf', { field: 'status', operator: 'isAnyOf', value: ['open', 'closed'] }, { status: { in: ['open', 'closed'] } }],
    ['foreign key by label', { field: 'assignee', value: 'ali' }, { assignee: { name: { contains: 'ali', mode: 'insensitive' } } }],
    ['number', { field: 'points', value: '5' }, { points: 5 }],
    ['number comparison', { field: 'points', operator: '>=', value: 5 }, { points: { gte: 5 } }],
    ['decimal', { field: 'amount', operator: '<', value: '9.99' }, { amount: { lt: '9.99' } }],
    ['date', { field: 'opened_at', operator: 'onOrAfter', value: '2026-01-01' }, { opened_at: { gte: new Date('2026-01-01') } }],
    ['boolean', { field: 'is_urgent', value: 'true' }, { is_urgent: true }],
    ['boolean false', { field: 'is_urgent', value: false }, { is_urgent: false }],
    ['migrated single-value filter', { field: 'points', operator: 'equals', value: '7' }, { points: 7 }],
  ])('%s', async (_name, condition, clause) => {
    m.getAssociatedOrganizations.mockResolvedValue([{ id: 'org-a' }]);
    expect(await whereOf([condition])).toEqual([clause]);
  });

  it('ANDs several conditions, two on one field for a range', async () => {
    m.getAssociatedOrganizations.mockResolvedValue([{ id: 'org-a' }]);
    const where = await whereOf([
      { field: 'opened_at', operator: 'onOrAfter', value: '2026-01-01' },
      { field: 'opened_at', operator: 'before', value: '2026-02-01' },
      { field: 'is_urgent', value: 'true' },
    ]);
    expect(where).toEqual([
      { opened_at: { gte: new Date('2026-01-01') } },
      { opened_at: { lt: new Date('2026-02-01') } },
      { is_urgent: true },
    ]);
  });
});

// Issue #1450: a labelField through a relation is selected as a nested select and read along the path.
describe('foreign key labels through a relation', () => {
  it('selects the label through one relation for a group-by field', async () => {
    m.ticketGroupBy.mockResolvedValue([{ snapshot_id: 's1', _count: { id: 3 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: { name: 'Plan A' } }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'snapshot_id');
    expect(m.snapshotFindMany.mock.calls[0][0].select).toEqual({ id: true, test_plan: { select: { name: true } } });
    expect(out).toEqual({ kind: 'single', data: [{ label: 'Plan A', count: 3 }] });
  });

  it('selects the label through two relations for a series field', async () => {
    m.ticketGroupBy.mockResolvedValue([{ status: 'open', run_id: 'r1', _count: { id: 2 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 'r1', plan_case: { case_version: { title: 'Login works' } } }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'status', 'run_id');
    expect(m.snapshotFindMany.mock.calls[0][0].select).toEqual({
      id: true, plan_case: { select: { case_version: { select: { title: true } } } },
    });
    expect(out).toEqual({ kind: 'multi', categories: ['open'], series: [{ label: 'Login works', data: [2] }] });
  });

  it('labels a bucketed series through a relation', async () => {
    m.ticketFindMany.mockResolvedValue([{ opened_at: new Date('2026-03-04T00:00:00Z'), snapshot_id: 's1' }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: { name: 'Plan A' } }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'opened_at', 'snapshot_id', undefined, 'month');
    expect(out).toMatchObject({ kind: 'multi', series: [{ label: 'Plan A', data: [1] }] });
  });

  it('shows (unnamed) when a relation on the path is not set', async () => {
    m.ticketGroupBy.mockResolvedValue([{ snapshot_id: 's1', _count: { id: 1 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: null }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'snapshot_id');
    expect(out).toEqual({ kind: 'single', data: [{ label: '(unnamed)', count: 1 }] });
  });

  it('keeps a single-column labelField as a flat select', async () => {
    m.ticketGroupBy.mockResolvedValue([{ assignee_id: 'u1', _count: { id: 1 } }]);
    m.userFindMany.mockResolvedValue([{ id: 'u1', name: 'Alice' }]);
    await aggregateForWidgetCore('api-user', 'ticket', 'assignee_id');
    expect(m.userFindMany.mock.calls[0][0].select).toEqual({ id: true, name: true });
  });
});

// Issue #1464: a list labelField is read with one merged nested select and composed by the list's rules (one space
// between parts, a date-time part through formatLabelValue, an integer enum part by its label). No 'name' fallback.
describe('foreign key labels of several parts', () => {
  it('composes a text part and a date-time part', async () => {
    const at = new Date('2026-11-27T09:30:00Z');
    m.ticketGroupBy.mockResolvedValue([{ capture_id: 's1', _count: { id: 4 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: { name: 'Regression' }, captured_at: at }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'capture_id');
    expect(m.snapshotFindMany.mock.calls[0][0].select).toEqual({
      id: true, test_plan: { select: { name: true } }, captured_at: true,
    });
    expect(out).toEqual({ kind: 'single', data: [{ label: `Regression ${dayjs(at).format('YYYY-MM-DD HH:mm')}`, count: 4 }] });
  });

  it('merges two parts through the same relation into one nested select, and shows a number part', async () => {
    m.ticketGroupBy.mockResolvedValue([{ status: 'open', seq_id: 's1', _count: { id: 2 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: { name: 'Plan', code: 'P-1' }, seq: 12 }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'status', 'seq_id');
    expect(m.snapshotFindMany.mock.calls[0][0].select).toEqual({
      id: true, test_plan: { select: { name: true, code: true } }, seq: true,
    });
    expect(out).toEqual({ kind: 'multi', categories: ['open'], series: [{ label: 'Plan P-1 12', data: [2] }] });
  });

  it('shows an enum part by its stored value and an integer enum part by its label; an empty part keeps its space', async () => {
    m.ticketGroupBy.mockResolvedValue([{ state_id: 's1', _count: { id: 1 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', state: 'final', tier: 1, note: null }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'state_id');
    expect(out).toEqual({ kind: 'single', data: [{ label: 'final pro ', count: 1 }] });
  });

  it('shows (unnamed) when every part is empty', async () => {
    m.ticketGroupBy.mockResolvedValue([{ capture_id: 's1', _count: { id: 1 } }]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: null, captured_at: null }]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'capture_id');
    expect(out).toEqual({ kind: 'single', data: [{ label: '(unnamed)', count: 1 }] });
  });

  it('reports two targets whose composed labels are the same (Issue #1462)', async () => {
    const at = new Date('2026-11-27T09:30:00Z');
    m.ticketGroupBy.mockResolvedValue([
      { capture_id: 's1', _count: { id: 1 } },
      { capture_id: 's2', _count: { id: 1 } },
    ]);
    m.snapshotFindMany.mockResolvedValue([
      { id: 's1', test_plan: { name: 'Regression' }, captured_at: at },
      // Ten seconds later: the label shows minutes, so both read the same.
      { id: 's2', test_plan: { name: 'Regression' }, captured_at: new Date(at.getTime() + 10_000) },
    ]);
    let problem: unknown;
    try {
      await aggregateForWidgetCore('api-user', 'ticket', 'capture_id');
    } catch (e) {
      problem = e instanceof WidgetProblemError ? e.problem : e;
    }
    expect(problem).toMatchObject({
      code: 'duplicateLabels', setting: 'group_by_field',
      params: { field: 'capture_id', labels: `Regression ${dayjs(at).format('YYYY-MM-DD HH:mm')}` },
    });
  });
});

// Issue #1462: two distinct values with the same label would be drawn as one band (bars on top of each other, the
// tooltip reading another category's numbers). The aggregate reports a `duplicateLabels` problem instead.
describe('duplicate labels', () => {
  const coreProblem = async (...args: Parameters<typeof aggregateForWidget>) => {
    try {
      await aggregateForWidgetCore('api-user', ...args);
    } catch (e) {
      if (e instanceof WidgetProblemError) return e.problem;
      throw e;
    }
    throw new Error('expected a WidgetProblemError');
  };
  // Two snapshots of the same test plan: two ids, one label.
  const twoSnapshotsOnePlan = [
    { id: 's1', test_plan: { name: 'Release 1.0 Regression' } },
    { id: 's2', test_plan: { name: 'Release 1.0 Regression' } },
    { id: 's3', test_plan: { name: 'Release 1.0 Smoke' } },
  ];

  it('single series: a repeated category label is a problem on the group-by field', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { snapshot_id: 's1', _count: { id: 26 } },
      { snapshot_id: 's2', _count: { id: 6 } },
      { snapshot_id: 's3', _count: { id: 32 } },
    ]);
    m.snapshotFindMany.mockResolvedValue(twoSnapshotsOnePlan);
    expect(await coreProblem('ticket', 'snapshot_id')).toEqual({
      code: 'duplicateLabels',
      setting: 'group_by_field',
      params: { entity: 'ticket', field: 'snapshot_id', labels: 'Release 1.0 Regression' },
    });
  });

  it('the Server Action returns the same problem as data', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { snapshot_id: 's1', _count: { id: 1 } },
      { snapshot_id: 's2', _count: { id: 1 } },
    ]);
    m.snapshotFindMany.mockResolvedValue(twoSnapshotsOnePlan);
    const result = await aggregateForWidget('ticket', 'snapshot_id');
    expect(result).toEqual({
      ok: false,
      problem: {
        code: 'duplicateLabels',
        setting: 'group_by_field',
        params: { entity: 'ticket', field: 'snapshot_id', labels: 'Release 1.0 Regression' },
      },
    });
  });

  it('multi series: a repeated category label is a problem on the group-by field', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { snapshot_id: 's1', status: 0, _count: { id: 1 } },
      { snapshot_id: 's2', status: 1, _count: { id: 1 } },
    ]);
    m.snapshotFindMany.mockResolvedValue(twoSnapshotsOnePlan);
    expect(await coreProblem('ticket', 'snapshot_id', 'status')).toMatchObject({
      code: 'duplicateLabels', setting: 'group_by_field', params: { field: 'snapshot_id' },
    });
  });

  it('multi series: a repeated series label is a problem on the series field', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { status: 0, snapshot_id: 's1', _count: { id: 1 } },
      { status: 0, snapshot_id: 's2', _count: { id: 1 } },
    ]);
    m.snapshotFindMany.mockResolvedValue(twoSnapshotsOnePlan);
    expect(await coreProblem('ticket', 'status', 'snapshot_id')).toEqual({
      code: 'duplicateLabels',
      setting: 'series_field',
      params: { entity: 'ticket', field: 'snapshot_id', labels: 'Release 1.0 Regression' },
    });
  });

  it('bucketed multi series: a repeated series label is a problem on the series field', async () => {
    m.ticketFindMany.mockResolvedValue([
      { opened_at: new Date('2026-03-04T00:00:00Z'), snapshot_id: 's1' },
      { opened_at: new Date('2026-03-05T00:00:00Z'), snapshot_id: 's2' },
    ]);
    m.snapshotFindMany.mockResolvedValue(twoSnapshotsOnePlan);
    expect(await coreProblem('ticket', 'opened_at', 'snapshot_id', undefined, 'month')).toMatchObject({
      code: 'duplicateLabels', setting: 'series_field', params: { field: 'snapshot_id' },
    });
  });

  it('several ids that all read (unknown) are a problem too', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { assignee_id: 'gone-1', _count: { id: 1 } },
      { assignee_id: 'gone-2', _count: { id: 1 } },
    ]);
    m.userFindMany.mockResolvedValue([]);
    expect(await coreProblem('ticket', 'assignee_id')).toMatchObject({
      code: 'duplicateLabels', params: { labels: '(unknown)' },
    });
  });

  it('several ids that all read (unnamed) are a problem too', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { snapshot_id: 's1', _count: { id: 1 } },
      { snapshot_id: 's2', _count: { id: 1 } },
    ]);
    m.snapshotFindMany.mockResolvedValue([{ id: 's1', test_plan: null }, { id: 's2', test_plan: null }]);
    expect(await coreProblem('ticket', 'snapshot_id')).toMatchObject({
      code: 'duplicateLabels', params: { labels: '(unnamed)' },
    });
  });

  it('names at most three repeated labels', async () => {
    const ids = ['a', 'b', 'c', 'd'].flatMap((l) => [`${l}1`, `${l}2`]);
    m.ticketGroupBy.mockResolvedValue(ids.map((id) => ({ assignee_id: id, _count: { id: 1 } })));
    m.userFindMany.mockResolvedValue(ids.map((id) => ({ id, name: id[0].toUpperCase() })));
    expect(await coreProblem('ticket', 'assignee_id')).toMatchObject({ params: { labels: 'A, B, C' } });
  });

  it('distinct labels and one (unspecified) are drawn', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { snapshot_id: 's1', _count: { id: 26 } },
      { snapshot_id: 's3', _count: { id: 6 } },
      { snapshot_id: null, _count: { id: 2 } },
    ]);
    m.snapshotFindMany.mockResolvedValue(twoSnapshotsOnePlan);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'snapshot_id');
    expect(out).toEqual({
      kind: 'single',
      data: [
        { label: 'Release 1.0 Regression', count: 26 },
        { label: 'Release 1.0 Smoke', count: 6 },
        { label: '(unspecified)', count: 2 },
      ],
    });
  });

  it('a nullable boolean labels null (unspecified), not a second No', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { is_urgent: true, _count: { id: 1 } },
      { is_urgent: false, _count: { id: 2 } },
      { is_urgent: null, _count: { id: 3 } },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'is_urgent');
    expect(out).toEqual({
      kind: 'single',
      data: [{ label: 'Yes', count: 1 }, { label: 'No', count: 2 }, { label: '(unspecified)', count: 3 }],
    });
  });

  // Prisma returns a new Date object per row; equal instants are one value, not two with the same label.
  it('equal timestamps in a bucketed series are one series', async () => {
    m.ticketFindMany.mockResolvedValue([
      { opened_at: new Date('2026-03-04T00:00:00Z'), status: 0, closed_at: undefined },
      { opened_at: new Date('2026-03-05T00:00:00Z'), status: 0 },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'opened_at', 'status', undefined, 'month');
    expect(out).toMatchObject({ kind: 'multi', series: [{ label: 'open', data: [2] }] });
  });

  it('a timestamp category of a two-field group-by finds its counts', async () => {
    const at = '2026-03-04T10:00:00.000Z';
    m.ticketGroupBy.mockResolvedValue([
      { status: 0, opened_at: new Date(at), _count: { id: 4 } },
      { status: 1, opened_at: new Date(at), _count: { id: 5 } },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'status', 'opened_at');
    expect(out).toMatchObject({ kind: 'multi', categories: ['open', 'closed'], series: [{ data: [4, 5] }] });
    expect((out as { series: unknown[] }).series).toHaveLength(1);
  });

  // A date-time label is String(date), without milliseconds: two instants in the same second are two values with one
  // label, so the widget reports the problem rather than showing milliseconds.
  it('date-time values in the same second are a duplicate-label problem', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { opened_at: new Date('2026-03-04T10:00:00.100Z'), _count: { id: 1 } },
      { opened_at: new Date('2026-03-04T10:00:00.200Z'), _count: { id: 2 } },
    ]);
    expect(await coreProblem('ticket', 'opened_at')).toEqual({
      code: 'duplicateLabels',
      setting: 'group_by_field',
      params: { entity: 'ticket', field: 'opened_at', labels: String(new Date('2026-03-04T10:00:00.100Z')) },
    });
  });

  it('date-time values in different seconds are labelled without milliseconds', async () => {
    const first = new Date('2026-03-04T10:00:00.100Z');
    const second = new Date('2026-03-04T10:00:01.100Z');
    m.ticketGroupBy.mockResolvedValue([
      { opened_at: first, _count: { id: 1 } },
      { opened_at: second, _count: { id: 2 } },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'opened_at');
    expect(out).toEqual({
      kind: 'single',
      data: [{ label: String(first), count: 1 }, { label: String(second), count: 2 }],
    });
  });
});

// Issue #1473: a widget sums a numeric field instead of counting records, on every path.
describe('sum of a value field', () => {
  // A stand-in for the Prisma.Decimal a Decimal column and its _sum arrive as.
  const decimal = (text: string) => ({ toString: () => text });
  const sum = { aggregate: 'sum', value_field: 'amount' };

  it('sums in the database for a single group-by, Decimal sums read exactly', async () => {
    m.ticketGroupBy.mockResolvedValue([
      { status: 'open', _sum: { amount: decimal('30.50') } },
      { status: 'closed', _sum: { amount: null } },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'status', undefined, undefined, undefined, undefined, sum);
    const args = m.ticketGroupBy.mock.calls[0][0];
    expect(args._sum).toEqual({ amount: true });
    expect(args._count).toBeUndefined();
    expect(out).toEqual({
      kind: 'single', value_field: 'amount',
      data: [{ label: 'open', count: 30.5 }, { label: 'closed', count: 0 }],
    });
  });

  it('sums in the database for a two-field group-by', async () => {
    m.ticketGroupBy.mockResolvedValue([{ status: 'open', is_urgent: true, _sum: { points: 8 } }]);
    const out = await aggregateForWidgetCore(
      'api-user', 'ticket', 'status', 'is_urgent', undefined, undefined, undefined, { aggregate: 'sum', value_field: 'points' },
    );
    expect(m.ticketGroupBy.mock.calls[0][0]._sum).toEqual({ points: true });
    expect(out).toEqual({ kind: 'multi', value_field: 'points', categories: ['open'], series: [{ label: 'Yes', data: [8] }] });
  });

  it('adds up a bucketed single query exactly, skipping empty values', async () => {
    m.ticketFindMany.mockResolvedValue([
      { opened_at: new Date('2026-03-04T00:00:00Z'), amount: decimal('0.1') },
      { opened_at: new Date('2026-03-20T00:00:00Z'), amount: decimal('0.2') },
      { opened_at: new Date('2026-03-21T00:00:00Z'), amount: null },
      { opened_at: new Date('2026-04-01T00:00:00Z'), amount: decimal('-5') },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'opened_at', undefined, undefined, 'month', undefined, sum);
    expect(m.ticketFindMany.mock.calls[0][0].select).toEqual({ opened_at: true, amount: true });
    expect(out).toEqual({
      kind: 'single', value_field: 'amount',
      data: [{ label: '2026-03', count: 0.3 }, { label: '2026-04', count: -5 }],
    });
  });

  it('adds up a bucketed two-field query per bucket and series', async () => {
    m.ticketFindMany.mockResolvedValue([
      { opened_at: new Date('2026-03-04T00:00:00Z'), status: 'open', amount: decimal('10.50') },
      { opened_at: new Date('2026-03-05T00:00:00Z'), status: 'open', amount: decimal('20.00') },
      { opened_at: new Date('2026-03-06T00:00:00Z'), status: 'closed', amount: decimal('99.99') },
    ]);
    const out = await aggregateForWidgetCore('api-user', 'ticket', 'opened_at', 'status', undefined, 'month', undefined, sum);
    expect(m.ticketFindMany.mock.calls[0][0].select).toEqual({ opened_at: true, status: true, amount: true });
    expect(out).toEqual({
      kind: 'multi', value_field: 'amount', categories: ['2026-03'],
      series: [{ label: 'open', data: [30.5] }, { label: 'closed', data: [99.99] }],
    });
  });

  it('counts records when the aggregate is count or left out, without value_field in the output', async () => {
    m.ticketGroupBy.mockResolvedValue([{ status: 'open', _count: { id: 2 } }]);
    const counted = await aggregateForWidgetCore('api-user', 'ticket', 'status', undefined, undefined, undefined, undefined, { aggregate: 'count' });
    expect(m.ticketGroupBy.mock.calls[0][0]._count).toEqual({ id: true });
    expect(counted).toEqual({ kind: 'single', data: [{ label: 'open', count: 2 }] });
  });

  it('passes the measure through the Server Action', async () => {
    m.ticketGroupBy.mockResolvedValue([{ status: 'open', _sum: { amount: decimal('1.25') } }]);
    const result = await aggregateForWidget('ticket', 'status', undefined, undefined, undefined, undefined, sum);
    expect(result).toEqual({ ok: true, output: { kind: 'single', value_field: 'amount', data: [{ label: 'open', count: 1.25 }] } });
  });

  it('refuses a sum the data source cannot answer before querying', async () => {
    const problemOf = async (measure: { aggregate?: string; value_field?: string }) => {
      const result = await aggregateForWidget('ticket', 'status', undefined, undefined, undefined, undefined, measure);
      return result.ok ? null : result.problem;
    };
    expect(await problemOf({ aggregate: 'sum' })).toMatchObject({ code: 'valueFieldRequired' });
    expect(await problemOf({ aggregate: 'sum', value_field: 'title' })).toMatchObject({ code: 'unknownField', setting: 'value_field' });
    expect(await problemOf({ aggregate: 'avg', value_field: 'amount' })).toMatchObject({ code: 'unknownAggregate' });
    expect(await problemOf({ aggregate: 'count', value_field: 'amount' })).toMatchObject({ code: 'valueFieldNeedsSum' });
    expect(m.ticketGroupBy).not.toHaveBeenCalled();
  });
});
