import { describe, expect, it } from 'vitest';

import {
  DEFAULT_PAGE_SIZE,
  MAX_PAGE_SIZE,
  buildFilter,
  buildOrderBy,
  clampPage,
  parsePageOpts,
  type RelationFilterMap,
} from './_pagination';

/**
 * Per-kind × operator coverage for buildFilter/buildOrderBy's clause-shape
 * dispatch (app-generator#753/#755/#756/cmd_1200(a)). This is the layer
 * every real crash in that lineage lived in (a pure function, no schema/
 * entity/browser needed) -- see docs/knowledge/list-filter-sort-typed-
 * columns.md's operator table, which this file exercises directly.
 */

describe('buildFilter', () => {
  describe('enum kind', () => {
    const kinds = { status: 'enum' as const };
    const enumMembers = { status: ['OPEN', 'CLOSED'] };

    it('defaults to equals for a bare value', () => {
      expect(buildFilter({ status: 'OPEN' }, new Set(['status']), kinds, {}, enumMembers)).toEqual([
        { status: 'OPEN' },
      ]);
    });

    it('applies not', () => {
      expect(
        buildFilter({ status: { operator: 'not', value: 'OPEN' } }, new Set(['status']), kinds, {}, enumMembers),
      ).toEqual([{ status: { not: { equals: 'OPEN' } } }]);
    });

    it('applies isAnyOf as an in-list', () => {
      expect(
        buildFilter(
          { status: { operator: 'isAnyOf', value: ['OPEN', 'CLOSED'] } },
          new Set(['status']),
          kinds,
          {},
          enumMembers,
        ),
      ).toEqual([{ status: { in: ['OPEN', 'CLOSED'] } }]);
    });

    it('drops a value that is not a real enum member (#756 Finding 3 -- e.g. a translated display label)', () => {
      expect(
        buildFilter({ status: 'Open (translated)' }, new Set(['status']), kinds, {}, enumMembers),
      ).toEqual([]);
    });

    it('filters isAnyOf down to only the valid members, dropping invalid ones', () => {
      expect(
        buildFilter(
          { status: { operator: 'isAnyOf', value: ['OPEN', 'bogus'] } },
          new Set(['status']),
          kinds,
          {},
          enumMembers,
        ),
      ).toEqual([{ status: { in: ['OPEN'] } }]);
    });

    it('drops the clause entirely when isAnyOf has no valid members left', () => {
      expect(
        buildFilter(
          { status: { operator: 'isAnyOf', value: ['bogus'] } },
          new Set(['status']),
          kinds,
          {},
          enumMembers,
        ),
      ).toEqual([]);
    });
  });

  describe('boolean kind (#756 Finding 2)', () => {
    const kinds = { is_active: 'boolean' as const };

    it('coerces the string "true" (the plain text filter box input) to a real boolean', () => {
      expect(buildFilter({ is_active: 'true' }, new Set(['is_active']), kinds)).toEqual([
        { is_active: true },
      ]);
    });

    it('coerces the string "false" to a real boolean', () => {
      expect(buildFilter({ is_active: 'false' }, new Set(['is_active']), kinds)).toEqual([
        { is_active: false },
      ]);
    });

    it('accepts a real boolean value unchanged', () => {
      expect(buildFilter({ is_active: true }, new Set(['is_active']), kinds)).toEqual([
        { is_active: true },
      ]);
    });
  });

  describe('number kind', () => {
    const kinds = { priority: 'number' as const };

    it('defaults to an exact equals for a bare value', () => {
      expect(buildFilter({ priority: 5 }, new Set(['priority']), kinds)).toEqual([{ priority: 5 }]);
    });

    it.each([
      ['!=', { not: { equals: 5 } }],
      ['>', { gt: 5 }],
      ['>=', { gte: 5 }],
      ['<', { lt: 5 }],
      ['<=', { lte: 5 }],
    ] as const)('applies operator %s', (operator, expected) => {
      expect(
        buildFilter({ priority: { operator, value: 5 } }, new Set(['priority']), kinds),
      ).toEqual([{ priority: expected }]);
    });

    it('drops the clause for a non-numeric value (NaN-guarded) rather than crashing', () => {
      expect(buildFilter({ priority: 'not-a-number' }, new Set(['priority']), kinds)).toEqual([]);
    });
  });

  describe('decimal kind (#756: JS-number IEEE-754 re-quantization)', () => {
    const kinds = { unit_price: 'decimal' as const };
    const decimalScales = { unit_price: 2 };

    it('re-quantizes a JS-number value that lost precision through the browser number input', () => {
      // 99.99 typed into <input type="number"> round-trips through IEEE-754
      // as 99.98999999999999488... -- toFixed(2) recovers the exact string.
      const imprecise = 99.99;
      expect(
        buildFilter({ unit_price: imprecise }, new Set(['unit_price']), kinds, {}, {}, decimalScales),
      ).toEqual([{ unit_price: '99.99' }]);
    });

    it('leaves a string value untouched (REST caller via parsePageOpts never went through the number input)', () => {
      expect(
        buildFilter({ unit_price: '99.99' }, new Set(['unit_price']), kinds, {}, {}, decimalScales),
      ).toEqual([{ unit_price: '99.99' }]);
    });

    it.each([
      ['!=', { not: { equals: '10.00' } }],
      ['>', { gt: '10.00' }],
      ['>=', { gte: '10.00' }],
      ['<', { lt: '10.00' }],
      ['<=', { lte: '10.00' }],
    ] as const)('applies operator %s after re-quantizing', (operator, expected) => {
      expect(
        buildFilter(
          { unit_price: { operator, value: 10 } },
          new Set(['unit_price']),
          kinds,
          {},
          {},
          decimalScales,
        ),
      ).toEqual([{ unit_price: expected }]);
    });

    it('drops the clause for an empty value', () => {
      expect(buildFilter({ unit_price: '' }, new Set(['unit_price']), kinds, {}, {}, decimalScales)).toEqual(
        [],
      );
    });

    it('drops the clause for a non-numeric string rather than crashing (found via cmd_1200(b) against a real consumer schema)', () => {
      expect(
        buildFilter(
          { unit_price: 'not-a-decimal' },
          new Set(['unit_price']),
          kinds,
          {},
          {},
          decimalScales,
        ),
      ).toEqual([]);
    });
  });

  describe('date kind (covers format: date / date-time / time -- all three dispatch through this same clause shape)', () => {
    const kinds = { due_at: 'date' as const };
    const d = new Date('2026-01-15T00:00:00.000Z');

    it('defaults to an exact equals for a bare value', () => {
      expect(buildFilter({ due_at: d.toISOString() }, new Set(['due_at']), kinds)).toEqual([
        { due_at: d },
      ]);
    });

    it.each([
      ['not', { not: { equals: d } }],
      ['after', { gt: d }],
      ['onOrAfter', { gte: d }],
      ['before', { lt: d }],
      ['onOrBefore', { lte: d }],
    ] as const)('applies operator %s', (operator, expected) => {
      expect(
        buildFilter({ due_at: { operator, value: d.toISOString() } }, new Set(['due_at']), kinds),
      ).toEqual([{ due_at: expected }]);
    });

    it('drops the clause for an unparseable date rather than crashing (#753 crash class)', () => {
      expect(buildFilter({ due_at: 'not-a-date' }, new Set(['due_at']), kinds)).toEqual([]);
    });
  });

  describe('string kind (default)', () => {
    it('defaults to a case-insensitive contains when no kind is given for the column', () => {
      expect(buildFilter({ name: 'foo' }, new Set(['name']))).toEqual([
        { name: { contains: 'foo', mode: 'insensitive' } },
      ]);
    });

    it.each([
      ['equals', { equals: 'foo', mode: 'insensitive' }],
      ['startsWith', { startsWith: 'foo', mode: 'insensitive' }],
      ['endsWith', { endsWith: 'foo', mode: 'insensitive' }],
    ] as const)('applies operator %s', (operator, expected) => {
      expect(
        buildFilter({ name: { operator, value: 'foo' } }, new Set(['name']), { name: 'string' }),
      ).toEqual([{ name: expected }]);
    });

    it('applies isAnyOf as an in-list', () => {
      expect(
        buildFilter(
          { name: { operator: 'isAnyOf', value: ['foo', 'bar'] } },
          new Set(['name']),
          { name: 'string' },
        ),
      ).toEqual([{ name: { in: ['foo', 'bar'] } }]);
    });
  });

  describe('cross-cutting behavior (independent of kind)', () => {
    it('drops a field outside the allow-list', () => {
      expect(buildFilter({ secret: 'x' }, new Set(['name']))).toEqual([]);
    });

    it('drops an empty-string value', () => {
      expect(buildFilter({ name: '' }, new Set(['name']))).toEqual([]);
    });

    it('drops a null value', () => {
      expect(buildFilter({ name: null }, new Set(['name']))).toEqual([]);
    });

    it('drops an empty-array value', () => {
      expect(buildFilter({ name: { operator: 'isAnyOf', value: [] } }, new Set(['name']))).toEqual([]);
    });

    it('filters a relation (FK labelField) column via a nested contains, ignoring the operator/kinds/allow-list', () => {
      const relations = { assignee: { field: 'name' } };
      expect(
        buildFilter(
          { assignee: { operator: 'is', value: 'Ann' } },
          new Set([]),
          {},
          relations,
        ),
      ).toEqual([{ assignee: { name: { contains: 'Ann', mode: 'insensitive' } } }]);
    });

    it('filters a dotted labelField (2 and 3 hops) via nested contains clauses (#1459)', () => {
      const relations = {
        progress_snapshot: { field: 'test_plan.name' },
        test_case_run: { field: 'test_plan_case.test_case_version.title' },
      };
      expect(buildFilter({ progress_snapshot: 'Plan' }, new Set([]), {}, relations)).toEqual([
        { progress_snapshot: { test_plan: { name: { contains: 'Plan', mode: 'insensitive' } } } },
      ]);
      expect(buildFilter({ test_case_run: { operator: 'equals', value: 'Login' } }, new Set([]), {}, relations)).toEqual([
        { test_case_run: { test_plan_case: { test_case_version: { title: { contains: 'Login', mode: 'insensitive' } } } } },
      ]);
    });

    it('filters creator / updater by the user name', () => {
      const relations = { creator: { field: 'name' }, updater: { field: 'name' } };
      expect(buildFilter({ creator: 'ann', updater: 'bob' }, new Set([]), {}, relations)).toEqual([
        { creator: { name: { contains: 'ann', mode: 'insensitive' } } },
        { updater: { name: { contains: 'bob', mode: 'insensitive' } } },
      ]);
    });

    it('drops a field named after an inherited Object.prototype member (not an own relation key)', () => {
      const relations = { assignee: { field: 'name' } };
      for (const field of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) {
        const filter: Record<string, string> = {};
        Object.defineProperty(filter, field, { value: 'x', enumerable: true });
        expect(buildFilter(filter, new Set(['name']), {}, relations)).toEqual([]);
      }
    });

    // Issue #1464: a label of several parts (a list labelField) or of a non-text column.
    describe('relation with label parts (#1464)', () => {
      const relations: RelationFilterMap = {
        snapshot: {
          parts: [
            { path: 'test_plan.name', kind: 'string' },
            { path: 'test_plan.code', kind: 'string' },
            { path: 'seq', kind: 'integer' },
          ],
        },
        run: { parts: [{ path: 'state', kind: 'enum', members: ['draft', 'final'] }, { path: 'done', kind: 'boolean' }] },
        dated: { parts: [{ path: 'on', kind: 'date' }] },
      };

      it('puts every token under one relation filter, the parts of one hop side by side', () => {
        expect(buildFilter({ snapshot: 'Smoke 12' }, new Set([]), {}, relations)).toEqual([
          {
            snapshot: {
              AND: [
                {
                  OR: [
                    { test_plan: { name: { contains: 'Smoke', mode: 'insensitive' } } },
                    { test_plan: { code: { contains: 'Smoke', mode: 'insensitive' } } },
                  ],
                },
                {
                  OR: [
                    { test_plan: { name: { contains: '12', mode: 'insensitive' } } },
                    { test_plan: { code: { contains: '12', mode: 'insensitive' } } },
                    { seq: { equals: 12 } },
                  ],
                },
              ],
            },
          },
        ]);
      });

      it('matches typed parts by value and ignores the operator', () => {
        expect(buildFilter({ run: { operator: 'equals', value: 'FIN true' } }, new Set([]), {}, relations)).toEqual([
          { run: { AND: [{ state: { in: ['final'] } }, { done: { equals: true } }] } },
        ]);
      });

      it('a label of one non-text part takes the whole value as one token', () => {
        expect(buildFilter({ dated: '2026-11' }, new Set([]), {}, relations)).toEqual([
          { dated: { on: { gte: new Date('2026-11-01T00:00:00Z'), lt: new Date('2026-12-01T00:00:00Z') } } },
        ]);
      });

      it('matches no row when a token can match no part (not a crash, not dropped)', () => {
        expect(buildFilter({ run: 'nothing' }, new Set([]), {}, relations)).toEqual([{ id: { in: [] } }]);
        expect(buildFilter({ dated: 'Nov' }, new Set([]), {}, relations)).toEqual([{ id: { in: [] } }]);
      });

      it('drops a blank value', () => {
        expect(buildFilter({ snapshot: '   ' }, new Set([]), {}, relations)).toEqual([]);
      });

      it('still refuses an inherited Object.prototype member as a relation name', () => {
        const filter: Record<string, string> = {};
        Object.defineProperty(filter, 'constructor', { value: 'x', enumerable: true });
        expect(buildFilter(filter, new Set([]), {}, relations)).toEqual([]);
      });
    });

    it('returns an empty array when filter is undefined', () => {
      expect(buildFilter(undefined, new Set(['name']))).toEqual([]);
    });
  });
});

describe('buildOrderBy', () => {
  it('defaults to id asc when sort is empty or undefined', () => {
    expect(buildOrderBy(undefined, new Set(['name']))).toEqual([{ id: 'asc' }]);
    expect(buildOrderBy([], new Set(['name']))).toEqual([{ id: 'asc' }]);
  });

  it('sorts by an allowed field in the requested direction', () => {
    expect(buildOrderBy([{ field: 'name', dir: 'desc' }], new Set(['name']))).toEqual([
      { name: 'desc' },
    ]);
  });

  it('drops a field outside the allow-list (and not a relation)', () => {
    expect(buildOrderBy([{ field: 'secret', dir: 'asc' }], new Set(['name']))).toEqual([
      { id: 'asc' },
    ]);
  });

  it('sorts a relation display column by the related row\'s labelField via a nested one-hop orderBy', () => {
    const relations = { assignee: { field: 'name' } };
    expect(buildOrderBy([{ field: 'assignee', dir: 'asc' }], new Set([]), relations)).toEqual([
      { assignee: { name: 'asc' } },
    ]);
  });

  it('sorts a dotted labelField (2 and 3 hops) via a nested orderBy (#1459)', () => {
    const relations = {
      progress_snapshot: { field: 'test_plan.name' },
      test_case_run: { field: 'test_plan_case.test_case_version.title' },
    };
    expect(
      buildOrderBy(
        [
          { field: 'progress_snapshot', dir: 'desc' },
          { field: 'test_case_run', dir: 'asc' },
        ],
        new Set([]),
        relations,
      ),
    ).toEqual([
      { progress_snapshot: { test_plan: { name: 'desc' } } },
      { test_case_run: { test_plan_case: { test_case_version: { title: 'asc' } } } },
    ]);
  });

  it('sorts creator / updater by the user name', () => {
    const relations = { creator: { field: 'name' }, updater: { field: 'name' } };
    expect(buildOrderBy([{ field: 'updater', dir: 'desc' }], new Set([]), relations)).toEqual([
      { updater: { name: 'desc' } },
    ]);
  });

  it('sorts a label of several parts by each part in labelField order (#1464)', () => {
    const relations: RelationFilterMap = {
      snapshot: { parts: [{ path: 'test_plan.name', kind: 'string' }, { path: 'captured_at', kind: 'date-time' }] },
    };
    expect(
      buildOrderBy([{ field: 'snapshot', dir: 'desc' }, { field: 'name', dir: 'asc' }], new Set(['name']), relations),
    ).toEqual([
      { snapshot: { test_plan: { name: 'desc' } } },
      { snapshot: { captured_at: 'desc' } },
      { name: 'asc' },
    ]);
  });

  it('keeps only allow-listed/relation fields when mixed with disallowed ones, preserving order', () => {
    const relations = { assignee: { field: 'name' } };
    expect(
      buildOrderBy(
        [
          { field: 'secret', dir: 'asc' },
          { field: 'name', dir: 'desc' },
          { field: 'assignee', dir: 'asc' },
        ],
        new Set(['name']),
        relations,
      ),
    ).toEqual([{ name: 'desc' }, { assignee: { name: 'asc' } }]);
  });
});

describe('buildOrderBy inherited-property names', () => {
  it('drops a sort field named after an inherited Object.prototype member', () => {
    const relations = { assignee: { field: 'name' } };
    for (const field of ['constructor', 'toString', '__proto__', 'hasOwnProperty']) {
      expect(buildOrderBy([{ field, dir: 'asc' }], new Set(['name']), relations)).toEqual([{ id: 'asc' }]);
    }
  });
});

describe('parsePageOpts search', () => {
  it('reads the trimmed search text', () => {
    expect(parsePageOpts(new URLSearchParams('search=%20nut%20')).search).toBe('nut');
  });

  it('leaves search unset when absent or blank', () => {
    expect('search' in parsePageOpts(new URLSearchParams(''))).toBe(false);
    expect('search' in parsePageOpts(new URLSearchParams('search=%20%20'))).toBe(false);
  });

  it('keeps the search apart from the f.<field> filters', () => {
    const opts = parsePageOpts(new URLSearchParams('search=a&f.name=b'));
    expect(opts.search).toBe('a');
    expect(opts.filter).toEqual({ name: 'b' });
  });
});

describe('clampPage page-size ceiling (ASVS V4.3.1)', () => {
  it('pins the ceiling at 200 rows and the default at 50', () => {
    expect(MAX_PAGE_SIZE).toBe(200);
    expect(DEFAULT_PAGE_SIZE).toBe(50);
  });

  it('caps a page size above the ceiling and bounds the Prisma take and skip with it', () => {
    expect(clampPage({ page: 0, pageSize: MAX_PAGE_SIZE + 1 })).toEqual({
      page: 0,
      pageSize: MAX_PAGE_SIZE,
      skip: 0,
      take: MAX_PAGE_SIZE,
    });
    const huge = clampPage({ page: 3, pageSize: 1_000_000 });
    expect(huge.take).toBe(MAX_PAGE_SIZE);
    expect(huge.skip).toBe(3 * MAX_PAGE_SIZE);
    expect(clampPage({ pageSize: Number.MAX_SAFE_INTEGER }).take).toBe(MAX_PAGE_SIZE);
  });

  it('keeps a page size at the ceiling and below it unchanged', () => {
    expect(clampPage({ pageSize: MAX_PAGE_SIZE }).take).toBe(MAX_PAGE_SIZE);
    expect(clampPage({ pageSize: 10 }).take).toBe(10);
  });

  it('raises a page size below one to one row and floors a fraction', () => {
    expect(clampPage({ pageSize: 0 }).take).toBe(1);
    expect(clampPage({ pageSize: -5 }).take).toBe(1);
    expect(clampPage({ pageSize: 12.9 }).take).toBe(12);
  });

  it('falls back to the default page size when none is given and never goes below page zero', () => {
    expect(clampPage(undefined)).toEqual({ page: 0, pageSize: DEFAULT_PAGE_SIZE, skip: 0, take: DEFAULT_PAGE_SIZE });
    expect(clampPage({ page: -4 }).page).toBe(0);
  });
});
