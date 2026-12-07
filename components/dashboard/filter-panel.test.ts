import { describe, it, expect } from 'vitest';
import { joinConditions, panelSpecOf, splitConditions } from './filter-panel';
import type { DashboardFilterSpec } from '@/lib/dashboard/filter-conditions';

const spec: DashboardFilterSpec = {
  fields: [
    { key: 'title', label: 'Title', kind: 'text' },
    { key: 'status', label: 'Status', kind: 'enum', options: ['open', 'closed'], enum_namespace: 'TaskStatus' },
    { key: 'points', label: 'Points', kind: 'number' },
    { key: 'due_on', label: 'Due On', kind: 'date', date_format: 'date' },
    { key: 'done', label: 'Done', kind: 'boolean' },
    { key: 'owner', label: 'Owner', kind: 'text', relation: true },
  ],
  allowed: ['title', 'status', 'points', 'due_on', 'done', 'owner_id'],
  kinds: { title: 'string', status: 'enum', points: 'number', due_on: 'date', done: 'boolean', owner_id: 'string' },
  relations: { owner: { field: 'name' } },
  enum_members: { status: ['open', 'closed'] },
  decimal_scales: {},
};

describe('panelSpecOf', () => {
  it('offers every field for filtering only, with translated labels and enum option labels', () => {
    const panel = panelSpecOf(spec, (f) => `L:${f.key}`, (_f, option) => (option === 'open' ? 'Open!' : undefined));
    expect(panel.sortKeys).toEqual([]);
    expect(panel.searchKeys).toEqual([]);
    expect(panel.filterKeys).toEqual(['title', 'status', 'points', 'due_on', 'done', 'owner']);
    expect(panel.fields[1]).toEqual({ key: 'status', label: 'L:status', kind: 'enum', options: ['open', 'closed'], optionLabels: { open: 'Open!' } });
  });
});

describe('splitConditions / joinConditions', () => {
  it('turns panel texts into conditions with the default operator, and a day range into onOrAfter / before', () => {
    expect(joinConditions(spec, { title: 'bug', due_on: '2026-01-01..2026-01-31', done: 'true', owner: 'ali', status: '' }, [])).toEqual([
      { field: 'title', value: 'bug' },
      { field: 'due_on', operator: 'onOrAfter', value: '2026-01-01' },
      { field: 'due_on', operator: 'before', value: '2026-02-01' },
      { field: 'done', value: 'true' },
      { field: 'owner', value: 'ali' },
    ]);
    expect(joinConditions(spec, { due_on: '..2026-01-31', title: '   ' }, [])).toEqual([
      { field: 'due_on', operator: 'before', value: '2026-02-01' },
    ]);
  });

  it('round-trips what the panel produces', () => {
    const filters = { title: 'bug', status: 'open', points: '4', due_on: '2026-01-01..2026-01-31', done: 'false', owner: 'ali' };
    expect(splitConditions(spec, joinConditions(spec, filters, []))).toEqual({ filters, others: [] });
  });

  it('reads default-operator conditions, including migrated `equals` ones on a non-text field, into the panel', () => {
    expect(splitConditions(spec, [
      { field: 'status', operator: 'equals', value: 'open' },
      { field: 'points', operator: '=', value: 4 },
      { field: 'done', value: true },
      { field: 'title', operator: 'contains', value: 'x' },
    ])).toEqual({ filters: { status: 'open', points: '4', done: 'true', title: 'x' }, others: [] });
  });

  it('keeps the conditions the panel cannot show, in their order', () => {
    const others = [
      { field: 'title', operator: 'equals', value: 'Exact' },
      { field: 'points', operator: '>', value: '3' },
      { field: 'owner_id', operator: 'equals', value: 'c1' },
      { field: 'status', operator: 'isAnyOf', value: ['open', 'closed'] },
      { field: 'due_on', operator: 'after', value: '2026-01-01' },
      { field: 'due_on', operator: 'before', value: 'not-a-day' },
    ];
    expect(splitConditions(spec, [{ field: 'points', value: '1' }, ...others])).toEqual({ filters: { points: '1' }, others });
    // A second default condition on one field cannot share the field's box either.
    expect(splitConditions(spec, [{ field: 'points', value: '1' }, { field: 'points', value: '2' }]).others)
      .toEqual([{ field: 'points', value: '2' }]);
    expect(joinConditions(spec, { points: '1' }, others)).toEqual([{ field: 'points', value: '1' }, ...others]);
  });
});
