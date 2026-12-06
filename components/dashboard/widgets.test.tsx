import React, { createRef } from 'react';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { vi, describe, it, expect, beforeEach } from 'vitest';
import Widgets, { type WidgetsHandle } from './widgets';

vi.mock('next-intl', () => ({
  useTranslations: (ns: string) =>
    Object.assign((key: string) => `${ns}:${key}`, { has: (key: string) => key === 'task' }),
  // The enum option labels the filter panel shows come from the enum's namespace.
  useMessages: () => ({ TaskStatus: { open: 'Open (translated)' } }),
}));

const catalog = vi.hoisted(() => ({
  entities: [
    { name: 'task', label: 'Task', groupable_fields: [] },
    { name: 'secret_note', label: 'Secret Note', groupable_fields: [] },
  ] as Array<{ name: string; label: string; groupable_fields: unknown[]; value_fields?: unknown[]; filter?: unknown }>,
}));

vi.mock('./catalog-source', () => ({
  get DASHBOARDABLE_ENTITIES() { return catalog.entities; },
  findDashboardEntity: (name: string) => catalog.entities.find((e) => e.name === name),
}));

vi.mock('@/lib/dashboard/readable-entities', () => ({
  getReadableDashboardEntityNames: vi.fn(),
}));

import { getReadableDashboardEntityNames } from '@/lib/dashboard/readable-entities';
const mockReadable = vi.mocked(getReadableDashboardEntityNames);

const baseRow = {
  id: 'w1',
  name: 'Tasks by status',
  entity_name: 'task',
  group_by_field: 'status',
  chart_type: 'column',
  stack_mode: null,
  group_by_bucket: null,
  timezone: 'utc',
  series_field: null,
  filter_conditions: [],
  order: 0,
};

const createNewRow = () => ({ ...baseRow, id: 'temp-new', name: '', entity_name: '', group_by_field: '' });

describe('dashboard widget editor', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    catalog.entities = [
      { name: 'task', label: 'Task', groupable_fields: [] },
      { name: 'secret_note', label: 'Secret Note', groupable_fields: [] },
    ];
    mockReadable.mockResolvedValue(['task']);
  });

  it('offers only the catalog entities the user can read, with translated labels', async () => {
    render(<Widgets initialFields={[{ ...baseRow, entity_name: '' }]} createNewRow={createNewRow} />);
    await waitFor(() => expect(mockReadable).toHaveBeenCalled());
    const input = screen.getByLabelText(/Fields:entityName/);
    fireEvent.mouseDown(input);
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).getByText('EntityLabel:task')).toBeInTheDocument();
    expect(within(listbox).queryByText(/secret/i)).not.toBeInTheDocument();
  });

  it('stores the entity key of the chosen data source', async () => {
    const ref = createRef<WidgetsHandle>();
    render(<Widgets ref={ref} initialFields={[{ ...baseRow, entity_name: '' }]} createNewRow={createNewRow} />);
    await waitFor(() => expect(mockReadable).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByLabelText(/Fields:entityName/)).toBeEnabled());
    fireEvent.mouseDown(screen.getByLabelText(/Fields:entityName/));
    const listbox = await screen.findByRole('listbox');
    fireEvent.click(within(listbox).getByText('EntityLabel:task'));
    expect(ref.current?.getFields()[0]).toMatchObject({ entity_name: 'task' });
  });

  it('keeps a valid stored entity_name unchanged', async () => {
    const ref = createRef<WidgetsHandle>();
    render(<Widgets ref={ref} initialFields={[baseRow]} createNewRow={createNewRow} />);
    await waitFor(() => expect(mockReadable).toHaveBeenCalled());
    expect(ref.current?.getFields()[0]).toMatchObject({ id: 'w1', entity_name: 'task', order: 0 });
  });

  it('flags a stored entity_name that is not a dashboard data source', async () => {
    render(<Widgets initialFields={[{ ...baseRow, entity_name: 'gone' }]} createNewRow={createNewRow} />);
    expect(await screen.findByText('DashboardWidgetEditor:unknownDataSource')).toBeInTheDocument();
  });

  it('warns when the stored data source exists but the user cannot read it', async () => {
    render(<Widgets initialFields={[{ ...baseRow, entity_name: 'secret_note' }]} createNewRow={createNewRow} />);
    expect(await screen.findByText('DashboardWidgetEditor:unreadableDataSource')).toBeInTheDocument();
  });

  it('says so when no entity opts into the dashboard', async () => {
    catalog.entities = [];
    mockReadable.mockResolvedValue([]);
    render(<Widgets initialFields={[]} createNewRow={createNewRow} />);
    expect(await screen.findByText(/DashboardWidgetEditor:noDashboardEntities/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'DashboardWidgetEditor:docsLinkLabel' })).toHaveAttribute('href', 'DashboardWidgetEditor:docsUrl');
  });

  it('adds, reorders and removes widgets and reports the order through getFields', async () => {
    const ref = createRef<WidgetsHandle>();
    render(<Widgets ref={ref} initialFields={[baseRow]} createNewRow={createNewRow} />);
    await waitFor(() => expect(mockReadable).toHaveBeenCalled());
    fireEvent.click(screen.getByText('DashboardWidgetEditor:addWidget'));
    expect(ref.current?.getFields().map((r) => r.id)).toEqual(['w1', 'temp-new']);
    fireEvent.click(screen.getAllByText('DashboardWidgetEditor:moveUp')[1]);
    expect(ref.current?.getFields().map((r) => [r.id, r.order])).toEqual([['temp-new', 0], ['w1', 1]]);
    fireEvent.click(screen.getAllByText('DashboardWidgetEditor:removeWidget')[0]);
    expect(ref.current?.getFields().map((r) => r.id)).toEqual(['w1']);
  });

  describe('field dropdowns', () => {
    const fields = [
      { name: 'status', label: 'Status', kind: 'enum', enum_values: ['open'] },
      { name: 'created_at', label: 'Created At', kind: 'datetime', datetime_format: 'date-time' },
      { name: 'owner_id', label: 'Owner', kind: 'fk', fk_target: 'user', fk_label_parts: [{ path: 'name', kind: 'string' }] },
    ];
    const statusFilter = {
      fields: [{ key: 'status', label: 'Status', kind: 'enum', options: ['open'] }],
      allowed: ['status'], kinds: { status: 'enum' }, relations: {}, enum_members: { status: ['open'] }, decimal_scales: {},
    };
    const valueFields = [
      { name: 'points', label: 'Points', kind: 'number' },
      { name: 'amount', label: 'Amount', kind: 'decimal' },
    ];
    beforeEach(() => {
      catalog.entities = [{ name: 'task', label: 'Task', groupable_fields: fields, value_fields: valueFields, filter: statusFilter }];
    });
    const columns = [
      { field: 'chart_type', valueOptions: [{ value: 'column', label: 'Column' }, { value: 'line', label: 'Line' }, { value: 'pie', label: 'Pie' }] },
      { field: 'aggregate', valueOptions: [{ value: 'count', label: 'Count' }, { value: 'sum', label: 'Sum' }] },
      { field: 'group_by_bucket', valueOptions: [{ value: '', label: '' }, { value: 'day', label: 'Day' }] },
      { field: 'stack_mode', valueOptions: [{ value: 'grouped', label: 'Grouped' }] },
    ];
    const open = async (initial: Record<string, unknown>) => {
      const ref = createRef<WidgetsHandle>();
      render(<Widgets ref={ref} initialFields={[{ ...baseRow, ...initial }]} createNewRow={createNewRow} columns={columns} />);
      await waitFor(() => expect(mockReadable).toHaveBeenCalled());
      await waitFor(() => expect(screen.getByLabelText(/Fields:groupByField/)).toBeEnabled());
      return ref;
    };

    it('lists the fields of the selected data source with their kind', async () => {
      await open({});
      fireEvent.mouseDown(screen.getByLabelText(/Fields:groupByField/));
      const listbox = await screen.findByRole('listbox');
      expect(within(listbox).getByText('Created At (DashboardWidgetEditor.fieldKind:datetime)')).toBeInTheDocument();
      expect(within(listbox).getByText('Owner (DashboardWidgetEditor.fieldKind:fk)')).toBeInTheDocument();
    });

    it('hides the bucket for a non-datetime group-by and the series for a pie', async () => {
      await open({ chart_type: 'pie' });
      expect(screen.queryByLabelText(/Fields:groupByBucket/)).not.toBeInTheDocument();
      expect(screen.queryByLabelText(/Fields:seriesField/)).not.toBeInTheDocument();
      expect(screen.queryByLabelText(/Fields:stackMode/)).not.toBeInTheDocument();
    });

    it('shows the bucket for a datetime group-by', async () => {
      await open({ group_by_field: 'created_at' });
      expect(screen.getByLabelText(/Fields:groupByBucket/)).toBeInTheDocument();
    });

    it('clears the fields when the data source changes', async () => {
      catalog.entities = [...catalog.entities, { name: 'bug', label: 'Bug', groupable_fields: [] }];
      mockReadable.mockResolvedValue(['task', 'bug']);
      const ref = await open({ series_field: 'owner_id' });
      fireEvent.mouseDown(screen.getByLabelText(/Fields:entityName/));
      const listbox = await screen.findByRole('listbox');
      fireEvent.click(within(listbox).getByText('Bug'));
      expect(ref.current?.getFields()[0]).toMatchObject({ entity_name: 'bug', group_by_field: '', series_field: null });
    });

    it('keeps the stored values of an unchanged widget', async () => {
      const ref = await open({ series_field: 'owner_id', stack_mode: 'grouped' });
      expect(ref.current?.getFields()[0]).toMatchObject({ group_by_field: 'status', series_field: 'owner_id', stack_mode: 'grouped' });
    });

    it('flags a stored group-by field the data source does not offer', async () => {
      await open({ group_by_field: 'gone' });
      expect(screen.getByText('DashboardWidgetEditor:unknownField')).toBeInTheDocument();
    });

    it('explains a filter on a field the data source does not offer', async () => {
      await open({ filter_conditions: [{ field: 'gone', value: 'x' }] });
      expect(screen.getByText('DashboardWidgetProblem:unknownField')).toBeInTheDocument();
    });

    it('explains a filter value that does not fit the filtered field', async () => {
      await open({ filter_conditions: [{ field: 'status', value: 'archived' }] });
      expect(screen.getByText('DashboardWidgetProblem:invalidFilterValue')).toBeInTheDocument();
    });

    // Issue #1473: a sum adds up one of the data source's numeric fields.
    it('offers the value field only for a sum, listing the numeric fields with their kind', async () => {
      const ref = await open({});
      expect(screen.queryByLabelText(/Fields:valueField/)).not.toBeInTheDocument();
      fireEvent.mouseDown(screen.getByLabelText(/Fields:aggregate/));
      fireEvent.click(within(await screen.findByRole('listbox')).getByText('Sum'));
      expect(screen.getByText('DashboardWidgetProblem:valueFieldRequired')).toBeInTheDocument();
      fireEvent.mouseDown(screen.getByLabelText(/Fields:valueField/));
      const listbox = await screen.findByRole('listbox');
      expect(within(listbox).getByText('Points (DashboardWidgetEditor.fieldKind:number)')).toBeInTheDocument();
      fireEvent.click(within(listbox).getByText('Amount (DashboardWidgetEditor.fieldKind:decimal)'));
      expect(ref.current?.getFields()[0]).toMatchObject({ aggregate: 'sum', value_field: 'amount' });
      expect(screen.queryByText(/^DashboardWidgetProblem:/)).not.toBeInTheDocument();
    });

    it('clears the value field when the aggregate goes back to count', async () => {
      const ref = await open({ aggregate: 'sum', value_field: 'amount' });
      fireEvent.mouseDown(screen.getByLabelText(/Fields:aggregate/));
      fireEvent.click(within(await screen.findByRole('listbox')).getByText('Count'));
      expect(ref.current?.getFields()[0]).toMatchObject({ aggregate: 'count', value_field: null });
      expect(screen.queryByLabelText(/Fields:valueField/)).not.toBeInTheDocument();
    });

    it('clears the value field when the data source changes', async () => {
      catalog.entities = [...catalog.entities, { name: 'bug', label: 'Bug', groupable_fields: [] }];
      mockReadable.mockResolvedValue(['task', 'bug']);
      const ref = await open({ aggregate: 'sum', value_field: 'amount' });
      fireEvent.mouseDown(screen.getByLabelText(/Fields:entityName/));
      fireEvent.click(within(await screen.findByRole('listbox')).getByText('Bug'));
      expect(ref.current?.getFields()[0]).toMatchObject({ entity_name: 'bug', value_field: null });
    });

    it('shows no problem for a consistent widget', async () => {
      await open({ filter_conditions: [{ field: 'status', value: 'open' }] });
      expect(screen.queryByText(/^DashboardWidgetProblem:/)).not.toBeInTheDocument();
    });
  });

  // The filter is the entity list's own panel, scoped to the data source (Issue #907).
  describe('filter panel', () => {
    const filter = {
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
    beforeEach(() => {
      catalog.entities = [
        { name: 'task', label: 'Task', groupable_fields: [{ name: 'status', label: 'Status', kind: 'enum', enum_values: ['open', 'closed'] }], filter },
        { name: 'bug', label: 'Bug', groupable_fields: [], filter: { ...filter, fields: [], allowed: ['title'], kinds: { title: 'string' }, relations: {} } },
      ];
      mockReadable.mockResolvedValue(['task', 'bug']);
    });
    const open = async (conditions: unknown[]) => {
      const ref = createRef<WidgetsHandle>();
      render(<Widgets ref={ref} initialFields={[{ ...baseRow, filter_conditions: conditions }]} createNewRow={createNewRow} />);
      await waitFor(() => expect(mockReadable).toHaveBeenCalled());
      const row = screen.getByTestId('widget-filter-0');
      fireEvent.click(within(row).getByTestId('list-filter-toggle'));
      return { ref, row };
    };
    const conditionsOf = (ref: React.RefObject<WidgetsHandle | null>) => ref.current?.getFields()[0].filter_conditions;

    it('offers every field the list can filter, without a search box or sort', async () => {
      const { row } = await open([]);
      for (const key of ['title', 'points', 'owner']) expect(within(row).getByTestId(`list-filter-${key}`)).toBeInTheDocument();
      expect(within(row).getByTestId('list-filter-due_on-from')).toBeInTheDocument();
      expect(within(row).getByTestId('list-filter-done-true')).toBeInTheDocument();
      expect(within(row).getByText('Open (translated)')).toBeInTheDocument();
      expect(within(row).queryByTestId('list-search')).not.toBeInTheDocument();
      expect(within(row).queryByTestId('list-sort-toggle')).not.toBeInTheDocument();
    });

    it('stores what is entered as conditions: text, choice, yes/no, relation label and a day range', async () => {
      const { ref, row } = await open([]);
      fireEvent.click(within(row).getByTestId('list-filter-status-closed'));
      fireEvent.click(within(row).getByTestId('list-filter-done-false'));
      fireEvent.change(within(row).getByTestId('list-filter-due_on-from'), { target: { value: '2026-01-01' } });
      fireEvent.change(within(row).getByTestId('list-filter-due_on-to'), { target: { value: '2026-01-31' } });
      fireEvent.change(within(row).getByTestId('list-filter-owner'), { target: { value: 'ali' } });
      fireEvent.change(within(row).getByTestId('list-filter-points'), { target: { value: '5' } });
      await waitFor(() => expect(conditionsOf(ref)).toEqual([
        { field: 'status', value: 'closed' },
        { field: 'points', value: '5' },
        { field: 'due_on', operator: 'onOrAfter', value: '2026-01-01' },
        { field: 'due_on', operator: 'before', value: '2026-02-01' },
        { field: 'done', value: 'false' },
        { field: 'owner', value: 'ali' },
      ]));
    });

    it('shows stored conditions in the panel and keeps the ones it cannot show as removable chips', async () => {
      const { ref, row } = await open([
        { field: 'title', value: 'login' },
        { field: 'due_on', operator: 'onOrAfter', value: '2026-03-01' },
        { field: 'points', operator: '>', value: '3' },
        { field: 'owner_id', operator: 'equals', value: 'c1' },
      ]);
      expect(within(row).getByTestId('list-filter-title')).toHaveValue('login');
      expect(within(row).getByTestId('list-filter-due_on-from')).toHaveValue('2026-03-01');
      expect(within(row).getByTestId('widget-filter-other-0-0')).toHaveTextContent('Points > 3');
      expect(within(row).getByTestId('widget-filter-other-0-1')).toHaveTextContent('owner_id equals c1');
      // Untouched, the stored list is kept as it is.
      expect(conditionsOf(ref)).toEqual([
        { field: 'title', value: 'login' },
        { field: 'due_on', operator: 'onOrAfter', value: '2026-03-01' },
        { field: 'points', operator: '>', value: '3' },
        { field: 'owner_id', operator: 'equals', value: 'c1' },
      ]);
      const chip = within(row).getByTestId('widget-filter-other-0-0');
      fireEvent.click(chip.querySelector('.MuiChip-deleteIcon')!);
      expect(conditionsOf(ref)).toEqual([
        { field: 'title', value: 'login' },
        { field: 'due_on', operator: 'onOrAfter', value: '2026-03-01' },
        { field: 'owner_id', operator: 'equals', value: 'c1' },
      ]);
    });

    it('drops the conditions the new data source cannot filter by when the data source changes', async () => {
      const { ref } = await open([{ field: 'title', value: 'x' }, { field: 'points', value: '2' }]);
      fireEvent.mouseDown(screen.getByLabelText(/Fields:entityName/));
      fireEvent.click(within(await screen.findByRole('listbox')).getByText('Bug'));
      expect(conditionsOf(ref)).toEqual([{ field: 'title', value: 'x' }]);
    });
  });
});
