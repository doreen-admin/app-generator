import { describe, it, expect } from 'vitest';
import { formatDateRange, nextDay, parseDateRange, previousDay } from './_list_query_date_range';

describe('date range text', () => {
  it('keeps either side of the range optional', () => {
    expect(parseDateRange('2026-01-01..2026-01-31')).toEqual({ from: '2026-01-01', to: '2026-01-31' });
    expect(parseDateRange('2026-01-01..')).toEqual({ from: '2026-01-01', to: '' });
    expect(parseDateRange('..2026-01-31')).toEqual({ from: '', to: '2026-01-31' });
    expect(parseDateRange('')).toEqual({ from: '', to: '' });
    expect(formatDateRange({ from: '2026-01-01', to: '' })).toBe('2026-01-01..');
    expect(formatDateRange({ from: '', to: '' })).toBe('');
  });

  it('round-trips', () => {
    for (const text of ['2026-01-01..2026-01-31', '2026-01-01..', '..2026-01-31']) {
      expect(formatDateRange(parseDateRange(text))).toBe(text);
    }
  });
});

describe('nextDay / previousDay', () => {
  it('steps over month and year ends and leap days', () => {
    expect(nextDay('2026-01-31')).toBe('2026-02-01');
    expect(nextDay('2026-12-31')).toBe('2027-01-01');
    expect(nextDay('2028-02-28')).toBe('2028-02-29');
    expect(previousDay('2026-03-01')).toBe('2026-02-28');
  });

  it('refuses text that is not a calendar day', () => {
    expect(nextDay('2026-02-30')).toBeNull();
    expect(nextDay('tomorrow')).toBeNull();
    expect(previousDay('2026-1-1')).toBeNull();
  });
});
