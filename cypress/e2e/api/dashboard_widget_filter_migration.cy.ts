// prisma/sql/dashboard_widget_filter_conditions_migration.sql (Issue #907) against PostgreSQL: a widget's former single
// filter (filter_field / filter_value) becomes one `equals` condition in filter_conditions, a widget without one gets
// an empty list, and the two former columns are gone. The template runs on a scratch copy of the former table shape
// (cypress/support/dashboard-filter-migration.ts), so the app's own table is not touched.
describe('dashboard widget filter migration template', () => {
  it('moves each single filter into a condition list and drops the former columns', () => {
    cy.task('db:runDashboardFilterMigration', [
      { id: 'w1', filter_field: 'status', filter_value: 'open' },
      { id: 'w2', filter_field: 'project_id', filter_value: 'cabc123' },
      { id: 'w3', filter_field: null, filter_value: null },
      { id: 'w4', filter_field: 'status', filter_value: '' },
      { id: 'w5', filter_field: '', filter_value: 'orphan value' },
      { id: 'w6', filter_field: 'title', filter_value: 'He said "hi" \\ bye' },
    ]).then((result) => {
      const { rows, columns } = result as { rows: Array<{ id: string; filter_conditions: unknown }>; columns: string[] };
      expect(columns).to.deep.equal(['filter_conditions', 'id']);
      expect(rows).to.deep.equal([
        { id: 'w1', filter_conditions: [{ field: 'status', operator: 'equals', value: 'open' }] },
        { id: 'w2', filter_conditions: [{ field: 'project_id', operator: 'equals', value: 'cabc123' }] },
        { id: 'w3', filter_conditions: [] },
        { id: 'w4', filter_conditions: [] },
        { id: 'w5', filter_conditions: [] },
        { id: 'w6', filter_conditions: [{ field: 'title', operator: 'equals', value: 'He said "hi" \\ bye' }] },
      ]);
    });
  });
});
