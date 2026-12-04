// The filter of a dashboard widget: a list of conditions (`dashboard_widget.filter_conditions`, a Json column), ANDed.
//
// A condition is one entry of the entity list's own filter (`FilterEntry` of lib/_pagination.ts) with its field name:
// `{ field, operator?, value }`. It is checked and turned into a Prisma clause by the list's `buildFilter`, with the
// data source's own allow-list, column kinds, relation display columns, enum members and decimal scales (generated
// into the dashboard catalog by `dashboard_filter_spec` in code_generator/generators.py). So a widget filters exactly
// what the entity list can filter, the same way. Issue #907.
//
// Pure and free of generated imports: the catalog's filter spec is passed in.
import { buildFilter, type ColumnFilterKind, type FilterEntry, type FilterValue } from '@/lib/_pagination';

/** One condition. `value` is a list only for `isAnyOf`. Without `operator`, the kind's default clause applies. */
export interface FilterCondition {
  field: string;
  operator?: string;
  value: FilterValue | FilterValue[];
}

/** How the widget editor's filter panel offers a field (lib/_list_query.ts kinds, plus `date`). */
export type DashboardFilterKind = 'text' | 'number' | 'decimal' | 'boolean' | 'enum' | 'date';

export interface DashboardFilterField {
  key: string;
  label: string;
  kind: DashboardFilterKind;
  /** Members of an `enum` field. */
  options?: string[];
  /** i18n namespace of the enum's option labels. */
  enum_namespace?: string;
  /** A `date` field's format: a day range is compared with UTC midnights. */
  date_format?: 'date' | 'date-time';
  /** A relation display column: filters by the related record's label. */
  relation?: boolean;
}

/** What a data source can be filtered by: the inputs of the entity list's `buildFilter`. */
export interface DashboardFilterSpec {
  /** What the editor's filter panel offers. */
  fields: DashboardFilterField[];
  /** The list's filter allow-list (scalar columns). */
  allowed: string[];
  kinds: Record<string, ColumnFilterKind>;
  /** Relation display name -> the related model's label column. */
  relations: Record<string, string>;
  enum_members: Record<string, string[]>;
  decimal_scales: Record<string, number>;
}

export const EMPTY_FILTER_SPEC: DashboardFilterSpec = {
  fields: [], allowed: [], kinds: {}, relations: {}, enum_members: {}, decimal_scales: {},
};

/** A widget may not carry more conditions than this. */
export const MAX_FILTER_CONDITIONS = 20;

/** The clause shape of a condition's field: a column kind, or `relation` for a relation display column. */
export type ConditionKind = ColumnFilterKind | 'relation';

// The operators `buildFilter` interprets for each kind. `equals` is accepted everywhere: for text it is a
// case-insensitive exact match, for every other kind it is the default clause (migrated single-value filters use it).
// The named defaults (`contains`, `is`, `=`) are spelled out so a stored condition can say what it means.
const OPERATORS: Record<ConditionKind, readonly string[]> = {
  string: ['contains', 'equals', 'startsWith', 'endsWith', 'isAnyOf'],
  enum: ['is', 'equals', 'not', 'isAnyOf'],
  boolean: ['is', 'equals'],
  number: ['=', 'equals', '!=', '>', '>=', '<', '<='],
  decimal: ['=', 'equals', '!=', '>', '>=', '<', '<='],
  date: ['is', 'equals', 'not', 'after', 'onOrAfter', 'before', 'onOrBefore'],
  relation: ['contains'],
};

export function operatorsOf(kind: ConditionKind): readonly string[] {
  return OPERATORS[kind];
}

const hasOwn = (obj: object, key: string) => Object.prototype.hasOwnProperty.call(obj, key);

/** The kind of `field` on a data source, or undefined when the data source cannot be filtered by it. */
export function conditionKindOf(spec: DashboardFilterSpec, field: string): ConditionKind | undefined {
  if (hasOwn(spec.relations, field)) return 'relation';
  if (spec.allowed.includes(field)) return hasOwn(spec.kinds, field) ? spec.kinds[field] : 'string';
  return undefined;
}

const isScalar = (v: unknown): v is FilterValue =>
  typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean';

/**
 * The stored or submitted value as a condition list, or null when it is not one: a list (at most
 * MAX_FILTER_CONDITIONS long) of objects with a non-empty `field`, an optional string `operator` and a scalar or
 * scalar-list `value`. A missing value (`undefined` / `null`) is an empty list.
 */
export function parseFilterConditions(raw: unknown): FilterCondition[] | null {
  if (raw === undefined || raw === null) return [];
  if (!Array.isArray(raw) || raw.length > MAX_FILTER_CONDITIONS) return null;
  const out: FilterCondition[] = [];
  for (const item of raw) {
    if (item === null || typeof item !== 'object' || Array.isArray(item)) return null;
    const { field, operator, value } = item as Record<string, unknown>;
    if (typeof field !== 'string' || field === '') return null;
    if (operator !== undefined && operator !== null && typeof operator !== 'string') return null;
    if (!(isScalar(value) || (Array.isArray(value) && value.every(isScalar)))) return null;
    out.push(operator ? { field, operator, value } : { field, value });
  }
  return out;
}

const NUMBER_PATTERN = /^-?\d+(\.\d+)?$/;

/** The condition's values, each as text, for the checks below and for messages. */
export function conditionValueText(c: FilterCondition): string {
  return (Array.isArray(c.value) ? c.value : [c.value]).map(String).join(', ');
}

function relationMap(spec: DashboardFilterSpec): Record<string, { field: string }> {
  const out: Record<string, { field: string }> = {};
  for (const [name, field] of Object.entries(spec.relations)) out[name] = { field };
  return out;
}

// Values travel as text, the way the list's query parameters do, so `buildFilter` converts them as it converts a
// list filter (a JSON number or boolean is accepted too and read the same way).
function asEntry(c: FilterCondition): FilterEntry {
  if (c.operator) {
    return { operator: c.operator, value: Array.isArray(c.value) ? c.value.map(String) : String(c.value) };
  }
  // Without an operator only one value applies (checkCondition refuses more).
  return String(Array.isArray(c.value) ? c.value[0] : c.value);
}

/** Why a condition cannot be applied, or null when it can. */
export type ConditionProblem =
  | { code: 'unknownField'; field: string }
  | { code: 'invalidFilterOperator'; field: string; kind: ConditionKind; operator: string }
  | { code: 'invalidFilterValue'; field: string; kind: ConditionKind; value: string };

export function checkCondition(spec: DashboardFilterSpec, c: FilterCondition): ConditionProblem | null {
  const kind = conditionKindOf(spec, c.field);
  if (!kind) return { code: 'unknownField', field: c.field };
  if (c.operator && !OPERATORS[kind].includes(c.operator)) {
    return { code: 'invalidFilterOperator', field: c.field, kind, operator: c.operator };
  }
  const value = conditionValueText(c);
  const invalid = { code: 'invalidFilterValue' as const, field: c.field, kind, value };
  const values = (Array.isArray(c.value) ? c.value : [c.value]).map((v) => String(v).trim());
  if (values.length === 0 || values.some((v) => v === '')) return invalid;
  if (Array.isArray(c.value) && c.value.length > 1 && c.operator !== 'isAnyOf') return invalid;
  // buildFilter reads any text other than 'true' as false, and Number() reads more than a plain number (hex, '1e3').
  if (kind === 'boolean' && values.some((v) => v !== 'true' && v !== 'false')) return invalid;
  if ((kind === 'number' || kind === 'decimal') && values.some((v) => !NUMBER_PATTERN.test(v))) return invalid;
  // buildFilter drops the members of an isAnyOf list the enum does not have and keeps the rest; a stored filter
  // must not silently mean less than it says.
  const members = hasOwn(spec.enum_members, c.field) ? spec.enum_members[c.field] : undefined;
  if (kind === 'enum' && members && values.some((v) => !members.includes(v))) return invalid;
  // What the list does with the value: a value it cannot use for the column (an unparseable date, a member the enum
  // does not have, ...) yields no clause at all.
  if (conditionClauses(spec, [c]).length === 0) return invalid;
  return null;
}

/** The Prisma `where` clauses of the conditions (ANDed by the caller), built by the entity list's `buildFilter`. */
export function conditionClauses(spec: DashboardFilterSpec, conditions: FilterCondition[]): Record<string, unknown>[] {
  const allowed = new Set(spec.allowed);
  const relations = relationMap(spec);
  // One call per condition: a field may carry several (a date range is an onOrAfter and a before).
  return conditions.flatMap((c) =>
    buildFilter({ [c.field]: asEntry(c) }, allowed, spec.kinds, relations, spec.enum_members, spec.decimal_scales),
  );
}
