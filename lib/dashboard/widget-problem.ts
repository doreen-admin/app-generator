// Why a dashboard widget cannot be shown, as data. One set of rules serves the aggregate (view time), the dashboard
// save validation and the widget editor, so a misconfiguration reads the same everywhere. Messages are not built here:
// the UI translates `code` (namespace DashboardWidgetProblem) with `params`. Pure and free of generated imports so the
// unit tests run on a clean checkout; the catalog is passed in.
import {
  checkCondition,
  conditionValueText,
  parseFilterConditions,
  EMPTY_FILTER_SPEC,
  MAX_FILTER_CONDITIONS,
  type ConditionKind,
  type DashboardFilterSpec,
} from './filter-conditions';

export type ProblemSetting =
  | 'entity_name'
  | 'group_by_field'
  | 'series_field'
  | 'filter_conditions'
  | 'group_by_bucket'
  | 'stack_mode'
  | 'timezone'
  | 'chart_type'
  | 'aggregate'
  | 'value_field';

export type ProblemCode =
  | 'noDataSources'       // the schema opts no entity in, so nothing can be charted
  | 'dataSourceUnavailable' // the entity is not (or no longer) opted in
  | 'noPermission'        // the viewer may not read the entity
  | 'unknownField'        // the field does not exist on the data source (or was removed)
  | 'bucketNeedsDatetime' // a time bucket on a field that is not a date or time
  | 'lineNeedsBucket'     // a line chart is a time series
  | 'stackNeedsSeries'    // a stack mode with no series field
  | 'timezoneNeedsDatetime' // a time zone on a field that is not a date-time
  | 'invalidFilterValue'  // a filter condition's value does not fit its field
  | 'invalidFilterOperator' // a filter condition's operator does not apply to its field
  | 'malformedFilter'     // filter_conditions is not a list of conditions
  | 'seriesSameAsGroup'   // the series splits by the field already grouped on
  | 'duplicateLabels'     // distinct values of the group-by / series field share a label (found in the data)
  | 'unknownAggregate'    // the aggregate is not one of WIDGET_AGGREGATES
  | 'valueFieldRequired'  // aggregate `sum` without a value field
  | 'valueFieldNeedsSum'  // a value field with aggregate `count`, which adds 1 per record
  | 'negativeValues';     // a pie chart or a normalized stack cannot draw a negative value (found in the data)

export interface WidgetProblem {
  code: ProblemCode;
  setting: ProblemSetting | null;
  /** Raw names and values; the UI turns entity / field names into labels. Strings only. */
  params: Record<string, string>;
}

export interface CatalogField {
  name: string;
  kind: 'boolean' | 'enum' | 'fk' | 'number' | 'datetime';
  enum_values?: string[];
  datetime_format?: 'date' | 'date-time';
}

/** A numeric field whose values a `sum` widget adds up (Issue #1473): an integer or a Decimal column. */
export interface CatalogValueField {
  name: string;
  kind: 'number' | 'decimal';
}

export interface CatalogEntity {
  name: string;
  groupable_fields: CatalogField[];
  /** What the data source can sum; without it, no value field is accepted. */
  value_fields?: CatalogValueField[];
  /** What the data source can be filtered by; without it, no condition is accepted. */
  filter?: DashboardFilterSpec;
}

export interface WidgetInput {
  entity_name?: string | null;
  group_by_field?: string | null;
  chart_type?: string | null;
  stack_mode?: string | null;
  series_field?: string | null;
  group_by_bucket?: string | null;
  timezone?: string | null;
  /** A list of filter conditions (filter-conditions.ts); anything else is a `malformedFilter`. */
  filter_conditions?: unknown;
  /** What each record adds: 1 (`count`, the default when absent) or the value of `value_field` (`sum`). */
  aggregate?: string | null;
  value_field?: string | null;
}

/** The members of the `DashboardWidgetAggregate` enum, in order. `count` is the default. */
export const WIDGET_AGGREGATES = ['count', 'sum'] as const;
export type WidgetAggregate = typeof WIDGET_AGGREGATES[number];

const isAggregate = (v: unknown): v is WidgetAggregate => (WIDGET_AGGREGATES as readonly unknown[]).includes(v);

/** The field a widget sums, or null when it counts records. Only meaningful for a widget without problems. */
export function summedField(widget: Pick<WidgetInput, 'aggregate' | 'value_field'>): string | null {
  return widget.aggregate === 'sum' && widget.value_field ? widget.value_field : null;
}

const problem = (code: ProblemCode, setting: ProblemSetting | null, params: Record<string, string> = {}): WidgetProblem =>
  ({ code, setting, params });

// The kind word a message shows for a condition's field (DashboardWidgetEditor.fieldKind).
const KIND_WORD: Record<ConditionKind, string> = {
  string: 'text', enum: 'enum', boolean: 'boolean', number: 'number', decimal: 'number', date: 'datetime', relation: 'fk',
};

/** The problems of a widget's filter conditions, judged with the data source's filter spec. */
export function findFilterProblems(entityName: string, spec: DashboardFilterSpec, raw: unknown): WidgetProblem[] {
  const conditions = parseFilterConditions(raw);
  if (!conditions) return [problem('malformedFilter', 'filter_conditions')];
  const problems: WidgetProblem[] = [];
  for (const c of conditions) {
    const p = checkCondition(spec, c);
    if (!p) continue;
    if (p.code === 'unknownField') {
      problems.push(problem('unknownField', 'filter_conditions', { entity: entityName, field: c.field }));
    } else if (p.code === 'invalidFilterOperator') {
      problems.push(problem('invalidFilterOperator', 'filter_conditions', { field: c.field, kind: KIND_WORD[p.kind], operator: p.operator }));
    } else {
      problems.push(problem('invalidFilterValue', 'filter_conditions', { field: c.field, kind: KIND_WORD[p.kind], value: conditionValueText(c) }));
    }
  }
  return problems;
}

/** Every problem of a widget configuration, most fundamental first. Empty when the widget can be drawn. */
export function findWidgetProblems(catalog: CatalogEntity[], widget: WidgetInput): WidgetProblem[] {
  if (catalog.length === 0) return [problem('noDataSources', null)];
  const entityName = widget.entity_name ?? '';
  const entity = catalog.find((e) => e.name === entityName);
  if (!entity) return [problem('dataSourceUnavailable', 'entity_name', { entity: entityName })];

  const problems: WidgetProblem[] = [];
  const fieldOf = (name: string) => entity.groupable_fields.find((f) => f.name === name);
  const unknown = (setting: ProblemSetting, name: string) =>
    problems.push(problem('unknownField', setting, { entity: entityName, field: name }));

  const groupName = widget.group_by_field ?? '';
  const group = fieldOf(groupName);
  if (!group) unknown('group_by_field', groupName);

  const seriesName = widget.series_field ?? '';
  if (seriesName) {
    if (!fieldOf(seriesName)) unknown('series_field', seriesName);
    else if (seriesName === groupName) problems.push(problem('seriesSameAsGroup', 'series_field', { field: seriesName }));
  }

  problems.push(...findFilterProblems(entityName, entity.filter ?? EMPTY_FILTER_SPEC, widget.filter_conditions));
  problems.push(...findValueProblems(entityName, entity, widget));

  if (group) {
    if (widget.group_by_bucket && group.kind !== 'datetime') {
      problems.push(problem('bucketNeedsDatetime', 'group_by_bucket', { field: groupName, kind: group.kind }));
    }
    if (widget.timezone && widget.timezone !== 'utc' && !(group.kind === 'datetime' && group.datetime_format === 'date-time')) {
      problems.push(problem('timezoneNeedsDatetime', 'timezone', { field: groupName, kind: group.kind }));
    }
  }
  return [...problems, ...findChartProblems(widget)];
}

/** The problems of what each record adds: the aggregate and its value field (Issue #1473). */
function findValueProblems(entityName: string, entity: CatalogEntity, widget: WidgetInput): WidgetProblem[] {
  const aggregate = widget.aggregate ?? 'count';
  const valueName = widget.value_field == null ? '' : String(widget.value_field);
  if (!isAggregate(aggregate)) {
    return [problem('unknownAggregate', 'aggregate', { value: String(aggregate), allowed: WIDGET_AGGREGATES.join(', ') })];
  }
  if (aggregate === 'count') {
    return valueName ? [problem('valueFieldNeedsSum', 'value_field', { field: valueName })] : [];
  }
  if (!valueName) return [problem('valueFieldRequired', 'value_field')];
  if (!(entity.value_fields ?? []).some((f) => f.name === valueName)) {
    return [problem('unknownField', 'value_field', { entity: entityName, field: valueName })];
  }
  return [];
}

/** An aggregate result, as far as the drawing rules need it (aggregate-core.ts's AggregateOutput). */
export type OutputValues =
  | { kind: 'single'; data: Array<{ count: number }> }
  | { kind: 'multi'; series: Array<{ data: number[] }> };

/**
 * The problems of drawing `output` with the widget's chart, found in the data (Issue #1473): a pie chart's slices and
 * a normalized stack's shares cannot show a negative value, which a `sum` can produce. Checked where the chart is
 * drawn: the aggregate request carries no chart type.
 */
export function findOutputProblems(widget: Pick<WidgetInput, 'chart_type' | 'stack_mode'>, output: OutputValues): WidgetProblem[] {
  const pie = widget.chart_type === 'pie';
  const normalized = widget.stack_mode === 'standardized' && (widget.chart_type === 'bar' || widget.chart_type === 'column');
  if (!pie && !normalized) return [];
  const values = output.kind === 'single' ? output.data.map((d) => d.count) : output.series.flatMap((s) => s.data);
  const negative = values.find((v) => v < 0);
  if (negative === undefined) return [];
  return pie
    ? [problem('negativeValues', 'chart_type', { chart: 'pie', value: String(negative) })]
    : [problem('negativeValues', 'stack_mode', { chart: 'standardized', value: String(negative) })];
}

/** The rules that need no catalog: how the chart type, time bucket, stack mode and series fit together. */
export function findChartProblems(widget: WidgetInput): WidgetProblem[] {
  const problems: WidgetProblem[] = [];
  if (widget.chart_type === 'line' && !widget.group_by_bucket) {
    problems.push(problem('lineNeedsBucket', 'group_by_bucket'));
  }
  if (widget.stack_mode && !widget.series_field) {
    problems.push(problem('stackNeedsSeries', 'stack_mode', { mode: widget.stack_mode }));
  }
  return problems;
}

/** At most this many repeated labels are named in a `duplicateLabels` problem. */
export const MAX_DUPLICATE_LABELS_NAMED = 3;

/**
 * The labels that occur more than once, in order of first occurrence. `labels` holds one label per distinct raw value
 * of a field (category or series), so a repeat means two different values would be drawn as one (Issue #1462). The
 * placeholders count too: several ids that all read '(unknown)' or '(unnamed)' would be merged the same way.
 */
export function findDuplicateLabels(labels: readonly string[]): string[] {
  const seen = new Set<string>();
  const repeated = new Set<string>();
  for (const label of labels) {
    if (seen.has(label)) repeated.add(label);
    else seen.add(label);
  }
  return [...repeated];
}

/** The `duplicateLabels` problem of a field whose labels repeat, or null when they are unique. */
export function duplicateLabelsProblem(
  entityName: string,
  setting: 'group_by_field' | 'series_field',
  fieldName: string,
  labels: readonly string[],
): WidgetProblem | null {
  const repeated = findDuplicateLabels(labels);
  if (repeated.length === 0) return null;
  return problem('duplicateLabels', setting, {
    entity: entityName,
    field: fieldName,
    labels: repeated.slice(0, MAX_DUPLICATE_LABELS_NAMED).join(', '),
  });
}

/** English text for callers that have no translations (the REST response, the thrown fallback). */
export function describeProblem(p: WidgetProblem): string {
  const { entity = '', field = '', kind = '', value = '', mode = '', operator = '', labels = '', allowed = '', chart = '' } = p.params;
  switch (p.code) {
    case 'noDataSources': return 'No entity is enabled for dashboards (x-display.dashboard: true), so there is no data source to chart.';
    case 'dataSourceUnavailable': return `Data source '${entity}' is not available for dashboards. Choose another data source.`;
    case 'noPermission': return `No permission to read the data source '${entity}'.`;
    case 'unknownField': return `Field '${field}' does not exist on data source '${entity}' (it may have been removed). Choose another field.`;
    case 'bucketNeedsDatetime': return `Field '${field}' (${kind}) cannot be bucketed by time because it is not a date or time field. Choose a date or time field, or clear the time bucket.`;
    case 'lineNeedsBucket': return 'A line chart plots a time series. Choose a time bucket.';
    case 'stackNeedsSeries': return `Stack mode '${mode}' needs a series field. Choose a series field or clear the stack mode.`;
    case 'timezoneNeedsDatetime': return `A time zone applies only to date-time fields; '${field}' is not one. Use UTC or choose a date-time field.`;
    case 'invalidFilterValue': return `Filter value '${value}' does not fit the field '${field}' (${kind}). Enter a matching value or remove the condition.`;
    case 'invalidFilterOperator': return `Filter operator '${operator}' does not apply to the field '${field}' (${kind}). Use another operator or remove the condition.`;
    case 'malformedFilter': return `filter_conditions must be a list of at most ${MAX_FILTER_CONDITIONS} conditions { field, operator?, value }.`;
    case 'seriesSameAsGroup': return `Series field '${field}' is the same as the group-by field. Choose a different series field.`;
    case 'duplicateLabels': return `Several values of '${field}' have the same label (${labels}), so the chart cannot tell them apart. Choose another field, or make the labels of '${field}' unique.`;
    case 'unknownAggregate': return `Aggregate '${value}' is not supported. Use one of: ${allowed}.`;
    case 'valueFieldRequired': return 'A sum needs a value field. Choose the numeric field to add up, or count records instead.';
    case 'valueFieldNeedsSum': return `Value field '${field}' applies only to a sum. Set the aggregate to sum, or clear the value field.`;
    case 'negativeValues': return chart === 'pie'
      ? `A pie chart cannot show a negative value (${value}). Choose another chart type, or filter out the records with negative values.`
      : `A normalized stack cannot show a negative value (${value}). Choose another stack mode, or filter out the records with negative values.`;
  }
}

/** Carries a problem through code that can only throw (the aggregate core, called by the REST route too). */
export class WidgetProblemError extends Error {
  readonly name = 'WidgetProblemError';
  constructor(public readonly problem: WidgetProblem) {
    super(describeProblem(problem));
  }
}
