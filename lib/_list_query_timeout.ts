// The query-side safeguard of the generated list query (Issue #901).
//
// A list may filter and sort only by a column with an index of its own, with one exception: an
// enum- or boolean-typed column stays searchable without an index (the Issue #726 exemption). A
// filter or sort on such a column can still scan the whole table, so the generated
// get<Entity>Page() runs that request's two queries (rows and count) inside one transaction whose
// statement_timeout is UNINDEXED_SEARCH_TIMEOUT_MS. A request that touches no such column runs as
// before, outside any transaction. A query cancelled by the timeout becomes a 400
// (ListQueryTimeoutError, an ApiError) that asks the caller to narrow the search.
//
// The one raw statement here sets a transaction-local setting; the Prisma query builder has no
// way to say it. It is allowlisted in code_generator/check_generated_allowlist.yaml.
import type { Prisma } from '@/app/generated/prisma/client';
import prisma from '@/lib/prisma';
import { ApiError } from '@/lib/api-error';
import type { PageOpts } from '@/lib/_pagination';

/** The client a list query runs on: the shared client, or the timed transaction's. */
export type ListQueryDb = Prisma.TransactionClient;

/** How long one statement of a list query on an unindexed enum / boolean column may run. */
export const UNINDEXED_SEARCH_TIMEOUT_MS = 5000;

// Waiting for a pooled connection is not the statement's time: give it the same allowance the
// generated services give their own interactive transactions (Prisma's default is 2000 ms).
const TRANSACTION_MAX_WAIT_MS = 5000;

/** The 400 a list query cancelled by its statement timeout answers. */
export class ListQueryTimeoutError extends ApiError {
  constructor() {
    super(400, 'The search took too long. Add a filter on another column, or search for a less common value.');
    this.name = 'ListQueryTimeoutError';
  }
}

function filterValueGiven(entry: unknown): boolean {
  const value = entry !== null && typeof entry === 'object' && !Array.isArray(entry)
    ? (entry as { value?: unknown }).value
    : entry;
  if (Array.isArray(value)) return value.length > 0;
  return value !== null && value !== undefined && value !== '';
}

/** True when the request filters (with a value) or sorts by one of `fields`. */
export function searchesUnindexed(opts: PageOpts, fields: ReadonlySet<string>): boolean {
  if (fields.size === 0) return false;
  if ((opts.sort ?? []).some((s) => fields.has(s.field))) return true;
  return Object.entries(opts.filter ?? {}).some(([field, entry]) => fields.has(field) && filterValueGiven(entry));
}

const STATEMENT_TIMEOUT_SQLSTATE = '57014';

/**
 * True for Postgres' "canceling statement due to statement timeout" (SQLSTATE 57014), however
 * the driver adapter wraps it: the code may sit on the error itself, on its `cause`, or in
 * Prisma's `meta`.
 */
export function isStatementTimeout(error: unknown, depth = 0): boolean {
  if (depth > 5 || error === null || typeof error !== 'object') return false;
  const e = error as Record<string, unknown>;
  if (e.code === STATEMENT_TIMEOUT_SQLSTATE || e.originalCode === STATEMENT_TIMEOUT_SQLSTATE) return true;
  if (typeof e.message === 'string' && e.message.includes('canceling statement due to statement timeout')) return true;
  return [e.cause, e.meta, e.driverAdapterError].some((inner) => isStatementTimeout(inner, depth + 1));
}

/**
 * Runs `run` in a transaction whose statements are cancelled after `timeoutMs`. Statements run
 * one after another on the transaction's connection, so `run` must not start them in parallel.
 */
export async function withListStatementTimeout<T>(
  run: (tx: Prisma.TransactionClient) => Promise<T>,
  timeoutMs: number = UNINDEXED_SEARCH_TIMEOUT_MS,
): Promise<T> {
  try {
    return await prisma.$transaction(
      async (tx) => {
        // set_config(..., true) is SET LOCAL: it ends with this transaction and never reaches the
        // pooled connection's next user. The value is a bound parameter.
        await tx.$queryRaw`SELECT set_config('statement_timeout', ${String(timeoutMs)}, true)::text AS value`;
        return run(tx);
      },
      // Two statements of at most timeoutMs each, plus slack for the round trips.
      { maxWait: TRANSACTION_MAX_WAIT_MS, timeout: timeoutMs * 2 + 2000 },
    );
  } catch (error) {
    if (isStatementTimeout(error)) throw new ListQueryTimeoutError();
    throw error;
  }
}
