// Issue #1464: the parts of a relation's label, as the list's filter / sort and the dashboard's FK labels read them.
import dayjs from 'dayjs';
import { describe, expect, it } from 'vitest';

import {
  MAX_LABEL_TOKENS,
  labelFilterWhere,
  labelPartLeaf,
  labelSelect,
  labelTokens,
  renderLabel,
  type LabelPart,
} from './_label_parts';

const text = (path: string): LabelPart => ({ path, kind: 'string' });

describe('labelSelect', () => {
  it('selects a column of the related row flat', () => {
    expect(labelSelect([text('name')])).toEqual({ name: true });
  });

  it('merges the parts that go through the same relation into one nested select', () => {
    expect(labelSelect([text('test_plan.name'), text('test_plan.code'), { path: 'captured_at', kind: 'date-time' }])).toEqual({
      test_plan: { select: { name: true, code: true } },
      captured_at: true,
    });
    expect(labelSelect([text('a.b.c'), text('a.d')])).toEqual({ a: { select: { b: { select: { c: true } }, d: true } } });
  });
});

describe('renderLabel (the rules of build_label_expression)', () => {
  it('joins the parts with one space, in labelField order', () => {
    expect(renderLabel({ test_plan: { name: 'Plan' }, code: 'X' }, [text('test_plan.name'), text('code')])).toBe('Plan X');
  });

  it('formats a date, a date-time and a time part with formatLabelValue', () => {
    const at = new Date('2026-11-27T09:30:00Z');
    const parts: LabelPart[] = [
      { path: 'on', kind: 'date' },
      { path: 'at', kind: 'date-time' },
      { path: 'daily', kind: 'time' },
    ];
    expect(renderLabel({ on: new Date('2026-11-27T00:00:00Z'), at, daily: at }, parts)).toBe(
      `2026-11-27 ${dayjs(at).format('YYYY-MM-DD HH:mm')} ${dayjs(at).format('HH:mm')}`,
    );
  });

  it('shows numbers, decimals, booleans and enum members as text, an integer enum by its label', () => {
    const parts: LabelPart[] = [
      { path: 'n', kind: 'integer' },
      { path: 'f', kind: 'number' },
      { path: 'd', kind: 'decimal' },
      { path: 'b', kind: 'boolean' },
      { path: 'e', kind: 'enum', members: ['draft', 'final'] },
      { path: 't', kind: 'integer', labels: ['free', 'pro'] },
    ];
    expect(renderLabel({ n: 0, f: 1.5, d: '12.50', b: false, e: 'final', t: 1 }, parts)).toBe('0 1.5 12.50 false final pro');
  });

  it('shows an empty part as an empty string (its separator stays) and null when every part is empty', () => {
    expect(renderLabel({ a: null, b: 'x' }, [text('a'), text('b')])).toBe(' x');
    expect(renderLabel({ a: null, rel: null }, [text('a'), text('rel.name')])).toBeNull();
    expect(renderLabel({ t: 5 }, [{ path: 't', kind: 'integer', labels: ['free'] }])).toBeNull();
  });
});

describe('labelTokens', () => {
  it('keeps the whole value as one token for a label of one part', () => {
    expect(labelTokens('  Release 1.0  ', 1)).toEqual(['Release 1.0']);
  });

  it('splits on whitespace for several parts, keeping a date and a time together', () => {
    expect(labelTokens('Regression  2026-11-27 10:30', 2)).toEqual(['Regression', '2026-11-27T10:30']);
    expect(labelTokens('2026-11-27 Regression', 2)).toEqual(['2026-11-27', 'Regression']);
  });

  it('ignores the words past the limit', () => {
    expect(labelTokens('a b c d e f g', 2)).toHaveLength(MAX_LABEL_TOKENS);
    expect(labelTokens('   ', 2)).toEqual([]);
  });
});

describe('labelPartLeaf', () => {
  it('matches a text part by a case-insensitive substring', () => {
    expect(labelPartLeaf(text('name'), 'Reg')).toEqual({ contains: 'Reg', mode: 'insensitive' });
  });

  it('matches an enum part by the members that contain the token (as shown), and nothing else', () => {
    const part: LabelPart = { path: 's', kind: 'enum', members: ['open', 'reopened', 'closed'] };
    expect(labelPartLeaf(part, 'OPEN')).toEqual({ in: ['open', 'reopened'] });
    expect(labelPartLeaf(part, 'zzz')).toBeUndefined();
  });

  it('matches an integer enum part by its labels, mapped back to the stored values', () => {
    const part: LabelPart = { path: 't', kind: 'integer', labels: ['free', 'premium', 'vip'] };
    expect(labelPartLeaf(part, 'pre')).toEqual({ in: [1] });
    expect(labelPartLeaf(part, '1')).toBeUndefined();
  });

  it('matches a number part only by an equal number (no partial digits)', () => {
    expect(labelPartLeaf({ path: 'n', kind: 'integer' }, '12')).toEqual({ equals: 12 });
    expect(labelPartLeaf({ path: 'n', kind: 'integer' }, '1.5')).toBeUndefined();
    expect(labelPartLeaf({ path: 'n', kind: 'integer' }, '99999999999999999999')).toBeUndefined();
    expect(labelPartLeaf({ path: 'n', kind: 'integer' }, 'abc')).toBeUndefined();
    expect(labelPartLeaf({ path: 'f', kind: 'number' }, '-1.5')).toEqual({ equals: -1.5 });
    expect(labelPartLeaf({ path: 'f', kind: 'number' }, '0x10')).toBeUndefined();
    expect(labelPartLeaf({ path: 'd', kind: 'decimal' }, '12.50')).toEqual({ equals: '12.50' });
    expect(labelPartLeaf({ path: 'd', kind: 'decimal' }, '1e3')).toBeUndefined();
  });

  it('matches a boolean part by true / false', () => {
    expect(labelPartLeaf({ path: 'b', kind: 'boolean' }, 'TRUE')).toEqual({ equals: true });
    expect(labelPartLeaf({ path: 'b', kind: 'boolean' }, 'false')).toEqual({ equals: false });
    expect(labelPartLeaf({ path: 'b', kind: 'boolean' }, 'yes')).toBeUndefined();
  });

  it('matches a date part by a UTC day, month or year', () => {
    const date: LabelPart = { path: 'on', kind: 'date' };
    expect(labelPartLeaf(date, '2026-11-27')).toEqual({
      gte: new Date('2026-11-27T00:00:00Z'), lt: new Date('2026-11-28T00:00:00Z'),
    });
    expect(labelPartLeaf(date, '2026-12')).toEqual({ gte: new Date('2026-12-01T00:00:00Z'), lt: new Date('2027-01-01T00:00:00Z') });
    expect(labelPartLeaf(date, '2026')).toEqual({ gte: new Date('2026-01-01T00:00:00Z'), lt: new Date('2027-01-01T00:00:00Z') });
    expect(labelPartLeaf(date, '2026-02-30')).toBeUndefined();
    expect(labelPartLeaf(date, '2026-13')).toBeUndefined();
    expect(labelPartLeaf(date, 'Nov')).toBeUndefined();
  });

  it('matches a date-time part by a day, month, year or minute in the zone the label is drawn in', () => {
    const at: LabelPart = { path: 'at', kind: 'date-time' };
    const day = dayjs('2026-11-27T00:00:00');
    expect(labelPartLeaf(at, '2026-11-27')).toEqual({ gte: day.toDate(), lt: day.add(1, 'day').toDate() });
    expect(labelPartLeaf(at, '2026-11')).toEqual({
      gte: dayjs('2026-11-01T00:00:00').toDate(), lt: dayjs('2026-12-01T00:00:00').toDate(),
    });
    const minute = dayjs('2026-11-27T09:05:00');
    expect(labelPartLeaf(at, '2026-11-27T9:05')).toEqual({ gte: minute.toDate(), lt: minute.add(1, 'minute').toDate() });
    expect(labelPartLeaf(at, '2026-11-27 09:05')).toEqual({ gte: minute.toDate(), lt: minute.add(1, 'minute').toDate() });
    expect(labelPartLeaf(at, '2026-11-27T25:00')).toBeUndefined();
    expect(labelPartLeaf(at, '2026-02-29')).toBeUndefined();
  });

  it('a value shown in a date-time label falls in the range its own text gives', () => {
    const stored = new Date('2026-11-27T23:59:40Z');
    const shown = dayjs(stored).format('YYYY-MM-DD HH:mm');
    const where = labelPartLeaf({ path: 'at', kind: 'date-time' }, shown) as { gte: Date; lt: Date };
    expect(where.gte.getTime()).toBeLessThanOrEqual(stored.getTime());
    expect(where.lt.getTime()).toBeGreaterThan(stored.getTime());
  });

  it('matches a time part by a minute HH:mm', () => {
    const time: LabelPart = { path: 't', kind: 'time' };
    const start = dayjs('1970-01-01T08:30:00');
    const leaf = labelPartLeaf(time, '8:30') as { gte: Date; lt?: Date };
    expect(leaf.gte).toEqual(start.toDate());
    if (leaf.lt) expect(leaf.lt).toEqual(start.add(1, 'minute').toDate());
    expect(labelPartLeaf(time, '24:00')).toBeUndefined();
    expect(labelPartLeaf(time, '08:61')).toBeUndefined();
    expect(labelPartLeaf(time, 'noon')).toBeUndefined();
  });
});

describe('labelFilterWhere', () => {
  const plan = text('test_plan.name');
  const captured: LabelPart = { path: 'captured_at', kind: 'date-time' };

  it('one text part: the whole value is one contains, as before Issue #1464', () => {
    expect(labelFilterWhere([plan], 'Release 1.0')).toEqual({ test_plan: { name: { contains: 'Release 1.0', mode: 'insensitive' } } });
  });

  it('every token must match at least one part: AND over tokens, OR over parts', () => {
    const day = dayjs('2026-11-27T00:00:00');
    expect(labelFilterWhere([plan, captured], 'Regression 2026-11-27')).toEqual({
      AND: [
        { test_plan: { name: { contains: 'Regression', mode: 'insensitive' } } },
        {
          OR: [
            { test_plan: { name: { contains: '2026-11-27', mode: 'insensitive' } } },
            { captured_at: { gte: day.toDate(), lt: day.add(1, 'day').toDate() } },
          ],
        },
      ],
    });
  });

  it('drops a typed part a token cannot be read as, keeping the others', () => {
    const seq: LabelPart = { path: 'seq', kind: 'integer' };
    expect(labelFilterWhere([plan, seq], 'Smoke 12')).toEqual({
      AND: [
        { test_plan: { name: { contains: 'Smoke', mode: 'insensitive' } } },
        { OR: [{ test_plan: { name: { contains: '12', mode: 'insensitive' } } }, { seq: { equals: 12 } }] },
      ],
    });
  });

  it('is null (no row matches) when a token can match no part', () => {
    const seq: LabelPart = { path: 'seq', kind: 'integer' };
    expect(labelFilterWhere([seq, captured], 'abc 12')).toBeNull();
    expect(labelFilterWhere([{ path: 'seq', kind: 'integer' }], 'abc')).toBeNull();
  });

  it('is undefined (no condition) for a blank value', () => {
    expect(labelFilterWhere([plan, captured], '  ')).toBeUndefined();
  });
});
