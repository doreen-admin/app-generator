import { describe, expect, it } from 'vitest';
import { formatTable, parseQueryLines, percentile, queryLabel, scenarioUrl, summarize } from './measure-request-queries.mjs';

describe('parseQueryLines', () => {
  it('reads plain and JSON-formatted slow-query lines and ignores the rest', () => {
    const json = JSON.stringify({
      level: 'warn',
      message: '[prisma slow-query 3ms] SELECT "public"."user"."id" FROM "public"."user" WHERE "id" = $1 -- params=[1 redacted]',
    });
    const text = [
      '▲ Next.js 16',
      '[prisma slow-query 12ms] SELECT 1 -- params=[0 redacted]',
      json,
      '{"level":"info","message":"Using direct database connection"}',
      '{not json',
    ].join('\n');
    expect(parseQueryLines(text)).toEqual([
      { durationMs: 12, sql: 'SELECT 1' },
      { durationMs: 3, sql: 'SELECT "public"."user"."id" FROM "public"."user" WHERE "id" = $1' },
    ]);
  });
});

describe('queryLabel', () => {
  it('names the verb and the first table, schema-qualified or not', () => {
    expect(queryLabel('SELECT "public"."user"."id" FROM "public"."user" WHERE 1')).toBe('SELECT user');
    expect(queryLabel('INSERT INTO "public"."audit_log" ("id") VALUES ($1)')).toBe('INSERT audit_log');
    expect(queryLabel('UPDATE "web_session" SET x = 1')).toBe('UPDATE web_session');
    expect(queryLabel('BEGIN')).toBe('BEGIN');
  });
});

describe('percentile / summarize / formatTable', () => {
  it('uses nearest rank and returns null for no values', () => {
    expect(percentile([5, 1, 3], 50)).toBe(3);
    expect(percentile([1, 2, 3, 4], 95)).toBe(4);
    expect(percentile([], 50)).toBeNull();
  });

  it('separates the first (cold) request from the warm ones', () => {
    const q = (n) => Array.from({ length: n }, () => ({ durationMs: 1, sql: 'SELECT 1' }));
    const row = summarize([
      { status: 200, latencyMs: 300.4, queries: q(5) },
      { status: 200, latencyMs: 20, queries: q(2) },
      { status: 200, latencyMs: 40, queries: q(3) },
    ]);
    expect(row).toEqual({
      status: '200',
      coldQueries: 5,
      coldLatencyMs: 300,
      warmQueriesMedian: 2,
      warmQueriesMax: 3,
      warmLatencyMedianMs: 20,
      warmLatencyP95Ms: 40,
    });
    expect(formatTable([{ name: 'x', ...row }])).toContain('| x | 200 | 5 | 300 | 2 / 3 | 20 / 40 |');
  });
});

describe('scenarioUrl', () => {
  const base = 'http://localhost:4321';

  it('resolves a path on the local test server', () => {
    expect(scenarioUrl(base, '/en/user?page=2').href).toBe('http://localhost:4321/en/user?page=2');
  });

  it.each(['@evil.example/x', '//evil.example/x', '/\\evil.example/x', 'http://evil.example/x', 'en/user', '', undefined])(
    'refuses %j, which is not a path on the test server',
    (path) => {
      expect(() => scenarioUrl(base, path)).toThrow(/scenario path/);
    },
  );
});
