// The parts of a relation's label (`x-relationship.labelField`), for the queries that read it: the list's filter and
// sort on a relation display column (lib/_pagination.ts) and the dashboard's group-by / series labels
// (lib/dashboard/aggregate-core.ts). Issue #1464.
//
// A labelField is one path (`name`, `test_plan.name`) or a list of paths (`[test_plan.name, captured_at]`). The
// generator (`relation_label_parts` in code_generator/helpers/label_field.py) turns it into one `LabelPart` per path,
// with the kind of the column at the end of the path. A part's kind decides how it reads in the label and how a filter
// token matches it.
//
// renderLabel() follows the rules of the label the generated pages draw (`build_label_expression` in
// code_generator/helpers/label_field.py): parts joined with one space, a date / time part through formatLabelValue, an
// integer enum part by its label, an empty part as ''. Keep the two in step.
//
// Pure: no Prisma import, usable from client and server code.
import dayjs from 'dayjs';
import { formatLabelValue } from '@/lib/_format';

export type LabelPartKind =
  | 'string'
  | 'enum'
  | 'integer'
  | 'number'
  | 'decimal'
  | 'boolean'
  | 'date'
  | 'date-time'
  | 'time';

export type LabelPart = {
  /** A column of the related row, or a dotted path through its to-one relations to one. */
  path: string;
  kind: LabelPartKind;
  /** `enum`: the stored members (the label shows the stored value). */
  members?: string[];
  /** `integer` with labels: the label shows `labels[value]` instead of the number. */
  labels?: string[];
};

/** Join of the parts in a label, as the generated pages draw it. */
export const LABEL_PART_SEPARATOR = ' ';

/** A filter value splits into at most this many tokens; the rest of the text is ignored. */
export const MAX_LABEL_TOKENS = 5;

/** Follows the path through the row; a relation that is not set (null) at any step gives undefined. */
export function readLabelPath(row: Record<string, unknown>, path: string): unknown {
  return path.split('.').reduce<unknown>(
    (cur, key) => (cur != null && typeof cur === 'object' ? (cur as Record<string, unknown>)[key] : undefined),
    row,
  );
}

/**
 * The Prisma `select` that reads every part: one nested select per relation hop, merged, so two parts through the
 * same relation read it once. ['name'] -> { name: true }; ['test_plan.name', 'test_plan.code', 'captured_at'] ->
 * { test_plan: { select: { name: true, code: true } }, captured_at: true }.
 */
export function labelSelect(parts: readonly LabelPart[]): Record<string, unknown> {
  const root: Record<string, unknown> = {};
  for (const part of parts) {
    const segments = part.path.split('.');
    let cursor = root;
    for (let i = 0; i < segments.length - 1; i++) {
      const existing = cursor[segments[i]] as { select: Record<string, unknown> } | undefined;
      const next = existing && typeof existing === 'object' ? existing : { select: {} };
      cursor[segments[i]] = next;
      cursor = next.select;
    }
    cursor[segments[segments.length - 1]] = true;
  }
  return root;
}

/** One part as the label shows it; '' for a part with no value. */
export function renderLabelPart(part: LabelPart, value: unknown): string {
  if (value === null || value === undefined) return '';
  switch (part.kind) {
    case 'date':
    case 'date-time':
    case 'time':
      return formatLabelValue(value, part.kind);
    case 'integer':
      if (part.labels) return part.labels[value as number] ?? '';
      return String(value);
    default:
      return String(value);
  }
}

/**
 * The label of a related row, or null when every part is empty (the caller shows its own placeholder). The parts are
 * joined as the generated pages join them, so a part with no value still leaves its separator.
 */
export function renderLabel(row: Record<string, unknown>, parts: readonly LabelPart[]): string | null {
  const texts = parts.map((p) => renderLabelPart(p, readLabelPath(row, p.path)));
  if (texts.every((t) => t === '')) return null;
  return texts.join(LABEL_PART_SEPARATOR);
}

// A date-time part shows `YYYY-MM-DD HH:mm`: the two halves are kept together as one token.
const DATE_AND_TIME = /(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})(?!\d)/g;

/**
 * The tokens of a filter value. One part: the whole value is one token (a text part matches it as before Issue
 * #1464). Several parts: the value splits on whitespace, every token must match at least one part. A date followed
 * by a time stays one token. At most MAX_LABEL_TOKENS tokens.
 */
export function labelTokens(value: string, partCount: number): string[] {
  const text = value.trim();
  if (text === '') return [];
  if (partCount <= 1) return [text];
  return text.replace(DATE_AND_TIME, '$1T$2').split(/\s+/).filter(Boolean).slice(0, MAX_LABEL_TOKENS);
}

const INTEGER_PATTERN = /^-?\d+$/;
const NUMBER_PATTERN = /^-?\d+(\.\d+)?$/;
const YEAR = /^(\d{4})$/;
const MONTH = /^(\d{4})-(\d{2})$/;
const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const MINUTE = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{1,2}):(\d{2})$/;
const TIME = /^(\d{1,2}):(\d{2})$/;

const range = (gte: Date, lt: Date) => ({ gte, lt });

// A calendar period of a `date` column. A date is stored as UTC midnight and shown from its ISO date (formatLabelValue),
// so the period is in UTC whatever the zone.
function utcPeriod(token: string): { gte: Date; lt: Date } | undefined {
  let m = DAY.exec(token);
  if (m) {
    const start = Date.UTC(+m[1], +m[2] - 1, +m[3]);
    if (new Date(start).getUTCDate() !== +m[3]) return undefined;
    return range(new Date(start), new Date(Date.UTC(+m[1], +m[2] - 1, +m[3] + 1)));
  }
  m = MONTH.exec(token);
  if (m) {
    if (+m[2] < 1 || +m[2] > 12) return undefined;
    return range(new Date(Date.UTC(+m[1], +m[2] - 1, 1)), new Date(Date.UTC(+m[1], +m[2], 1)));
  }
  m = YEAR.exec(token);
  if (m) return range(new Date(Date.UTC(+m[1], 0, 1)), new Date(Date.UTC(+m[1] + 1, 0, 1)));
  return undefined;
}

// A period of a `date-time` column, in the zone the label is drawn in: formatLabelValue formats with dayjs in the
// zone of the process, and so does this.
function localPeriod(token: string): { gte: Date; lt: Date } | undefined {
  const minute = MINUTE.exec(token);
  if (minute) {
    const day = `${minute[1]}-${minute[2]}-${minute[3]}`;
    const hhmm = `${minute[4].padStart(2, '0')}:${minute[5]}`;
    const start = dayjs(`${day}T${hhmm}:00`);
    // dayjs rolls an impossible date or time (02-30, 25:00) over; the label never shows one.
    if (!start.isValid() || start.format('YYYY-MM-DD HH:mm') !== `${day} ${hhmm}`) return undefined;
    return range(start.toDate(), start.add(1, 'minute').toDate());
  }
  let unit: 'day' | 'month' | 'year';
  let text: string;
  if (DAY.test(token)) {
    unit = 'day';
    text = token;
  } else if (MONTH.test(token)) {
    unit = 'month';
    text = `${token}-01`;
  } else if (YEAR.test(token)) {
    unit = 'year';
    text = `${token}-01-01`;
  } else {
    return undefined;
  }
  const start = dayjs(`${text}T00:00:00`);
  if (!start.isValid() || start.format('YYYY-MM-DD') !== text) return undefined;
  return range(start.toDate(), start.add(1, unit).toDate());
}

// A `time` column (time of day; Prisma anchors it to 1970-01-01) shown as `HH:mm` in the zone of the process.
function timeMinute(token: string): Record<string, Date> | undefined {
  const m = TIME.exec(token);
  if (!m || +m[1] > 23 || +m[2] > 59) return undefined;
  const start = dayjs(`1970-01-01T${m[1].padStart(2, '0')}:${m[2]}:00`);
  const startUtc = start.toDate();
  const end = start.add(1, 'minute').toDate();
  // The column compares times of day in UTC: a minute that ends at UTC midnight has no upper bound below it.
  if (end.getUTCHours() === 0 && end.getUTCMinutes() === 0) return { gte: startUtc };
  return { gte: startUtc, lt: end };
}

const lower = (s: string) => s.toLocaleLowerCase();

/**
 * The Prisma condition one filter token puts on one part's column, or undefined when the token cannot match the part
 * (a word against a number, a text that no enum member contains, ...). Typed parts match by value, not by text.
 */
export function labelPartLeaf(part: LabelPart, token: string): unknown {
  switch (part.kind) {
    case 'string':
      return { contains: token, mode: 'insensitive' };
    case 'enum': {
      const hits = (part.members ?? []).filter((m) => lower(m).includes(lower(token)));
      return hits.length > 0 ? { in: hits } : undefined;
    }
    case 'integer': {
      if (part.labels) {
        const hits = part.labels.flatMap((l, i) => (lower(l).includes(lower(token)) ? [i] : []));
        return hits.length > 0 ? { in: hits } : undefined;
      }
      if (!INTEGER_PATTERN.test(token)) return undefined;
      const n = Number(token);
      return Number.isSafeInteger(n) ? { equals: n } : undefined;
    }
    case 'number':
      return NUMBER_PATTERN.test(token) ? { equals: Number(token) } : undefined;
    case 'decimal':
      return NUMBER_PATTERN.test(token) ? { equals: token } : undefined;
    case 'boolean': {
      const t = lower(token);
      return t === 'true' || t === 'false' ? { equals: t === 'true' } : undefined;
    }
    case 'date':
      return utcPeriod(token);
    case 'date-time':
      return localPeriod(token);
    case 'time':
      return timeMinute(token);
    default:
      return undefined;
  }
}

/** `leaf` under the dotted path: ('test_plan.name', v) -> { test_plan: { name: v } }. */
export function nestPath(path: string, leaf: unknown): Record<string, unknown> {
  const segments = path.split('.');
  let out: unknown = leaf;
  for (let i = segments.length - 1; i >= 0; i--) out = { [segments[i]]: out };
  return out as Record<string, unknown>;
}

/**
 * The condition a filter value puts on the related row (without the relation itself), or null when some token
 * matches no part (no row can match). Each token is an OR over the parts it can match; the tokens are ANDed. All of
 * it sits under one relation, so the query joins the relation once.
 */
export function labelFilterWhere(parts: readonly LabelPart[], value: string): Record<string, unknown> | null | undefined {
  const tokens = labelTokens(value, parts.length);
  if (tokens.length === 0) return undefined;
  const perToken: Record<string, unknown>[] = [];
  for (const token of tokens) {
    const alternatives = parts.flatMap((p) => {
      const leaf = labelPartLeaf(p, token);
      return leaf === undefined ? [] : [nestPath(p.path, leaf)];
    });
    if (alternatives.length === 0) return null;
    perToken.push(alternatives.length === 1 ? alternatives[0] : { OR: alternatives });
  }
  return perToken.length === 1 ? perToken[0] : { AND: perToken };
}
