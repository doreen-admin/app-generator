import { beforeEach, describe, expect, it, vi } from 'vitest';

const { transaction, queryRaw } = vi.hoisted(() => ({ transaction: vi.fn(), queryRaw: vi.fn() }));
vi.mock('@/lib/prisma', () => ({ default: { $transaction: transaction } }));

import {
  ListQueryTimeoutError,
  UNINDEXED_SEARCH_TIMEOUT_MS,
  isStatementTimeout,
  searchesUnindexed,
  withListStatementTimeout,
} from './_list_query_timeout';
import { ApiError } from './api-error';

const UNINDEXED = new Set(['status', 'is_active']);

describe('searchesUnindexed', () => {
  it('is false for a request that neither filters nor sorts by an unindexed column', () => {
    expect(searchesUnindexed({}, UNINDEXED)).toBe(false);
    expect(searchesUnindexed({ filter: { name: 'a' }, sort: [{ field: 'name', dir: 'asc' }] }, UNINDEXED)).toBe(false);
    expect(searchesUnindexed({ filter: { status: 'open' } }, new Set())).toBe(false);
  });

  it('is true for a sort by one', () => {
    expect(searchesUnindexed({ sort: [{ field: 'is_active', dir: 'desc' }] }, UNINDEXED)).toBe(true);
  });

  it('is true for a filter on one that carries a value, bare or with an operator', () => {
    expect(searchesUnindexed({ filter: { status: 'open' } }, UNINDEXED)).toBe(true);
    expect(searchesUnindexed({ filter: { is_active: false } }, UNINDEXED)).toBe(true);
    expect(searchesUnindexed({ filter: { status: { operator: 'isAnyOf', value: ['a', 'b'] } } }, UNINDEXED)).toBe(true);
  });

  it('ignores an empty filter value, which buildFilter drops too', () => {
    expect(searchesUnindexed({ filter: { status: '' } }, UNINDEXED)).toBe(false);
    expect(searchesUnindexed({ filter: { status: null } }, UNINDEXED)).toBe(false);
    expect(searchesUnindexed({ filter: { status: { operator: 'isAnyOf', value: [] } } }, UNINDEXED)).toBe(false);
  });
});

describe('isStatementTimeout', () => {
  it('recognises SQLSTATE 57014 wherever the driver adapter puts it', () => {
    expect(isStatementTimeout({ code: '57014' })).toBe(true);
    expect(isStatementTimeout({ code: 'P2010', meta: { driverAdapterError: { cause: { originalCode: '57014' } } } })).toBe(true);
    expect(isStatementTimeout(Object.assign(new Error('wrapped'), { cause: { code: '57014' } }))).toBe(true);
    expect(isStatementTimeout(new Error('canceling statement due to statement timeout'))).toBe(true);
  });

  it('does not mistake other errors for it', () => {
    expect(isStatementTimeout(new Error('connection refused'))).toBe(false);
    expect(isStatementTimeout({ code: 'P2028' })).toBe(false);
    expect(isStatementTimeout(null)).toBe(false);
    expect(isStatementTimeout('57014')).toBe(false);
  });
});

describe('withListStatementTimeout', () => {
  beforeEach(() => {
    transaction.mockReset();
    queryRaw.mockReset();
    transaction.mockImplementation(async (fn: (tx: unknown) => Promise<unknown>) => fn({ $queryRaw: queryRaw }));
  });

  it('sets a transaction-local statement timeout, as a bound value, before the queries run', async () => {
    const order: string[] = [];
    queryRaw.mockImplementation(async () => { order.push('set_config'); return [{ value: '5000' }]; });
    const result = await withListStatementTimeout(async () => { order.push('query'); return 'rows'; });

    expect(result).toBe('rows');
    expect(order).toEqual(['set_config', 'query']);
    const [strings, ...values] = queryRaw.mock.calls[0];
    expect(strings.join('?')).toContain("set_config('statement_timeout', ?, true)");
    expect(values).toEqual([String(UNINDEXED_SEARCH_TIMEOUT_MS)]);
    expect(transaction.mock.calls[0][1]).toMatchObject({ maxWait: expect.any(Number), timeout: expect.any(Number) });
  });

  it('turns a cancelled statement into a 400 that asks for a narrower search', async () => {
    queryRaw.mockResolvedValue([]);
    const failure = withListStatementTimeout(async () => {
      throw Object.assign(new Error('db error'), { code: 'P2010', meta: { driverAdapterError: { cause: { originalCode: '57014' } } } });
    });
    await expect(failure).rejects.toBeInstanceOf(ListQueryTimeoutError);
    await expect(failure).rejects.toBeInstanceOf(ApiError);
    await expect(failure).rejects.toMatchObject({ statusCode: 400 });
  });

  it('passes any other error through unchanged', async () => {
    queryRaw.mockResolvedValue([]);
    const boom = new Error('connection refused');
    await expect(withListStatementTimeout(async () => { throw boom; })).rejects.toBe(boom);
  });
});
