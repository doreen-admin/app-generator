// Between a widget's stored filter conditions and the entity list's filter panel (components/_standard/ListQueryPanel.tsx).
//
// The widget editor shows the list's own panel for the data source. The panel keeps one text per field, which is a
// condition with the field's default operator (contains for text, equals otherwise, label contains for a relation),
// or a From / To day range for a date field (onOrAfter the From day, before the day after To). A stored condition the
// panel cannot show (another operator, a field the panel does not offer such as a migrated foreign-key id, a second
// condition on one field) is kept as it is and listed beside the panel. Issue #907.
// Pure and free of generated imports, so the editor's unit tests run on a clean checkout.
import type { ListFieldSpec, ListQuerySpec } from '@/lib/_list_query';
import { formatDateRange, nextDay, parseDateRange, previousDay } from '@/lib/_list_query_date_range';
import type { DashboardFilterField, DashboardFilterSpec, FilterCondition } from '@/lib/dashboard/filter-conditions';

/** The operators that mean the kind's default clause, i.e. what the panel sends. */
const DEFAULT_OPERATORS: Record<DashboardFilterField['kind'], readonly string[]> = {
  text: ['contains'],
  enum: ['is', 'equals'],
  boolean: ['is', 'equals'],
  number: ['=', 'equals'],
  decimal: ['=', 'equals'],
  date: [],
};

/** The panel's spec for a data source: filters only (no search box, no sort). */
export function panelSpecOf(
  spec: DashboardFilterSpec,
  label: (field: DashboardFilterField) => string,
  optionLabel: (field: DashboardFilterField, option: string) => string | undefined,
): ListQuerySpec {
  const fields: ListFieldSpec[] = spec.fields.map((f) => {
    const out: ListFieldSpec = { key: f.key, label: label(f), kind: f.kind };
    if (f.kind === 'enum' && f.options) {
      out.options = f.options;
      const labels: Record<string, string> = {};
      for (const option of f.options) {
        const text = optionLabel(f, option);
        if (text !== undefined) labels[option] = text;
      }
      out.optionLabels = labels;
    }
    return out;
  });
  return { fields, sortKeys: [], searchKeys: [], filterKeys: fields.map((f) => f.key) };
}

const singleText = (c: FilterCondition): string | null => {
  const v = Array.isArray(c.value) ? (c.value.length === 1 ? c.value[0] : null) : c.value;
  return v === null ? null : String(v);
};

/** The panel texts the conditions amount to, and the conditions the panel cannot show (in their stored order). */
export function splitConditions(
  spec: DashboardFilterSpec,
  conditions: FilterCondition[],
): { filters: Record<string, string>; others: FilterCondition[] } {
  const filters: Record<string, string> = {};
  const ranges: Record<string, { from: string; to: string }> = {};
  const others: FilterCondition[] = [];
  for (const c of conditions) {
    const field = spec.fields.find((f) => f.key === c.field);
    const text = singleText(c);
    if (!field || text === null || text === '') {
      others.push(c);
      continue;
    }
    if (field.kind === 'date') {
      const range = ranges[c.field] ?? { from: '', to: '' };
      if (c.operator === 'onOrAfter' && range.from === '' && nextDay(text) !== null) {
        ranges[c.field] = { ...range, from: text };
      } else if (c.operator === 'before' && range.to === '' && previousDay(text) !== null) {
        ranges[c.field] = { ...range, to: previousDay(text)! };
      } else {
        others.push(c);
      }
      continue;
    }
    const isDefault = c.operator === undefined || DEFAULT_OPERATORS[field.kind].includes(c.operator);
    if (isDefault && !(c.field in filters)) filters[c.field] = text;
    else others.push(c);
  }
  for (const [key, range] of Object.entries(ranges)) filters[key] = formatDateRange(range);
  return { filters, others };
}

/** The conditions of the panel texts, followed by the conditions the panel does not show. */
export function joinConditions(
  spec: DashboardFilterSpec,
  filters: Record<string, string>,
  others: FilterCondition[],
): FilterCondition[] {
  const out: FilterCondition[] = [];
  for (const field of spec.fields) {
    const text = filters[field.key] ?? '';
    if (text.trim() === '') continue;
    if (field.kind === 'date') {
      const { from, to } = parseDateRange(text);
      if (from !== '') out.push({ field: field.key, operator: 'onOrAfter', value: from });
      // The To day counts in full: the condition is "before the next day". A day that is not one is kept as typed,
      // so the check reports it instead of dropping it.
      if (to !== '') out.push({ field: field.key, operator: 'before', value: nextDay(to) ?? to });
      continue;
    }
    out.push({ field: field.key, value: text });
  }
  return [...out, ...others];
}
