// A day range typed into the filter panel's From / To boxes for a `date` field (components/_standard/ListQueryPanel.tsx).
//
// The panel keeps one text per filtered field (ListQueryState.filters), so a range is kept as `<from>..<to>`, either
// side optional (`2026-01-01..`, `..2026-01-31`). Days are `YYYY-MM-DD`. The entity list does not filter dates through
// the panel; the dashboard widget editor does (components/dashboard/filter-panel.ts turns a range into conditions).
// Web only: the Expo copy of lib/_list_query.ts has no date filter.

export interface DateRange {
  from: string;
  to: string;
}

const SEPARATOR = '..';

/** The two days of a range text; a side that is not given is ''. */
export function parseDateRange(text: string): DateRange {
  const at = text.indexOf(SEPARATOR);
  if (at < 0) return { from: text.trim(), to: '' };
  return { from: text.slice(0, at).trim(), to: text.slice(at + SEPARATOR.length).trim() };
}

/** The range text of two days; '' (not filtered) when neither is given. */
export function formatDateRange(range: DateRange): string {
  return range.from === '' && range.to === '' ? '' : `${range.from}${SEPARATOR}${range.to}`;
}

/** The day after `day` (`YYYY-MM-DD`), or null when `day` is not a calendar day. */
export function nextDay(day: string): string | null {
  const d = parseDay(day);
  if (!d) return null;
  d.setUTCDate(d.getUTCDate() + 1);
  return d.toISOString().slice(0, 10);
}

/** The day before `day` (`YYYY-MM-DD`), or null when `day` is not a calendar day. */
export function previousDay(day: string): string | null {
  const d = parseDay(day);
  if (!d) return null;
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

function parseDay(day: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return null;
  const d = new Date(`${day}T00:00:00Z`);
  // 2026-02-30 rolls over to March: not a calendar day.
  return Number.isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== day ? null : d;
}
