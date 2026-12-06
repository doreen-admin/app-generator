// Save-time check of a dashboard's widgets, with the same rules the widgets are drawn by (widget-problem.ts), so a
// misconfigured widget is rejected in the editor instead of failing when the dashboard is viewed. Free of generated
// imports: the catalog is passed in.
import { AppError, type MessageArgs } from '@/lib/_errors';
import {
  findWidgetProblems,
  describeProblem,
  type CatalogEntity,
  type WidgetInput,
  type WidgetProblem,
} from './widget-problem';
import { parseFilterConditions } from './filter-conditions';

type LabelledField = CatalogEntity['groupable_fields'][number] & { label?: string };
type LabelledValueField = NonNullable<CatalogEntity['value_fields']>[number] & { label?: string };
type LabelledCatalog = Array<{
  name: string;
  label?: string;
  groupable_fields: LabelledField[];
  value_fields?: LabelledValueField[];
  filter?: CatalogEntity['filter'];
}>;

// The message key renders in the form's language; names in it are the schema's display labels.
function messageArgs(catalog: LabelledCatalog, problem: WidgetProblem, widgetEntity: string, where: string): MessageArgs {
  const { entity = '', field = '', kind = '', value = '', mode = '' } = problem.params;
  const entityDef = catalog.find((e) => e.name === (entity || widgetEntity));
  const fieldLabel = entityDef?.groupable_fields.find((f) => f.name === field)?.label
    ?? entityDef?.value_fields?.find((f) => f.name === field)?.label
    ?? entityDef?.filter?.fields.find((f) => f.key === field)?.label
    ?? field;
  return {
    where, entity: entity ? (entityDef?.label ?? entity) : '', field: fieldLabel, kind, value, mode,
    operator: problem.params.operator ?? '',
    allowed: problem.params.allowed ?? '',
    chart: problem.params.chart ?? '',
  };
}

type StoredWidget = WidgetInput & { id?: string };

const SETTINGS: Array<keyof WidgetInput> = [
  'entity_name', 'group_by_field', 'chart_type', 'stack_mode', 'series_field', 'group_by_bucket',
  'timezone', 'filter_conditions', 'aggregate', 'value_field',
];

// filter_conditions is a list: compared by content. A missing list and an empty one are the same filter. A missing
// aggregate is the column's default, count.
const settingKey = (widget: StoredWidget, key: keyof WidgetInput) => {
  if (key === 'filter_conditions') return JSON.stringify(widget[key] ?? []);
  if (key === 'aggregate') return widget.aggregate ?? 'count';
  return widget[key] ?? null;
};

const unchanged = (widget: StoredWidget, stored: StoredWidget | undefined) =>
  !!stored && SETTINGS.every((key) => settingKey(widget, key) === settingKey(stored, key));

function malformedFilterError(index: number, widget: StoredWidget & { name?: string | null }): AppError {
  const where = `#${index + 1}${widget.name ? ` "${widget.name}"` : ''}: `;
  const problem: WidgetProblem = { code: 'malformedFilter', setting: 'filter_conditions', params: {} };
  return new AppError(
    'VALIDATION',
    `widgets[${index}]: ${describeProblem(problem)}`,
    'widgets',
    'invalid',
    'DashboardWidgetProblem.malformedFilter',
    { where, entity: '', field: '', kind: '', value: '', mode: '', operator: '', allowed: '', chart: '' },
  );
}

/**
 * Throws a field-level validation error for the first widget that cannot be drawn.
 *
 * A widget saved earlier and left untouched is not re-judged (`stored` holds the dashboard's current widgets): a
 * dashboard whose data source was later removed stays editable, and only the widgets the user changes or adds are
 * held to the rules. With no data source in the schema there is nothing to judge against, so nothing is rejected.
 */
export function validateWidgets(catalog: LabelledCatalog, widgets: unknown, stored: StoredWidget[] = []): void {
  if (!Array.isArray(widgets)) return;
  // The shape of filter_conditions is checked whatever the catalog holds: the column is a Json list, and a value that
  // is not one (null, an object, a string) would otherwise reach the database write.
  widgets.forEach((raw, index) => {
    const widget = (raw ?? {}) as StoredWidget & { name?: string | null };
    // Left out, the column keeps its value (or its default, []); null is not a list and the column is not nullable.
    const conditions = widget.filter_conditions;
    if (conditions === null || (conditions !== undefined && parseFilterConditions(conditions) === null)) {
      throw malformedFilterError(index, widget);
    }
  });
  if (catalog.length === 0) return;
  widgets.forEach((raw, index) => {
    const widget = (raw ?? {}) as StoredWidget & { name?: string | null };
    if (widget.id && unchanged(widget, stored.find((s) => s.id === widget.id))) return;
    const [problem] = findWidgetProblems(catalog, widget);
    if (!problem) return;
    // Language-neutral reference to the widget: its position and name.
    const where = `#${index + 1}${widget.name ? ` "${widget.name}"` : ''}: `;
    throw new AppError(
      'VALIDATION',
      `widgets[${index}]: ${describeProblem(problem)}`,
      'widgets',
      'invalid',
      `DashboardWidgetProblem.${problem.code}`,
      messageArgs(catalog, problem, widget.entity_name ?? '', where),
    );
  });
}
