// Transactions of the generated service layer, and joining one from an after-hook (Issue #1502).
//
// `add<Entity>` / `update<Entity>` / `delete<Entity>` (lib/<entity>/service.ts) each run their write in one
// transaction, opened by `runInTransaction`, and call the hand-written hooks (`afterCreate(tx, id)`, ...)
// inside it. A hook that must write another entity atomically with the parent passes the hook's `tx` to the
// checked entry point's `InTx` form:
//
//   export async function afterCreate(tx: Tx, id: string) {
//     await checkedAddUserStageProgressInTx(tx, actorId, ...);   // lib/user_stage_progress/checked.ts
//   }
//
// `joinTransaction(tx, fn)` runs `fn` with `tx` as the ambient transaction: every `runInTransaction` reached
// from `fn` runs its body on `tx` instead of opening a transaction of its own, so the same permission,
// validation, audit and hook steps run inside the parent's transaction, and a throw anywhere rolls back the
// parent as well. Work a service does only once its write has committed (notifications, cache invalidation,
// removing stored files) is registered with `afterCommit` and runs once the transaction that owns `tx`
// commits; it does not run when that transaction rolls back.
//
// Only an explicit join joins: a service call reached from a hook without `joinTransaction` opens its own
// transaction, as before. A write that needs its own isolation level (the Serializable transaction of an
// item-reservation entity) or an external call after the commit (x-payment's Checkout Session) refuses to
// join, because the outer transaction cannot give it either.
import { AsyncLocalStorage } from 'node:async_hooks';
import type { Prisma, PrismaClient } from '@/app/generated/prisma/client';
import prisma from '@/lib/prisma';

/** The transaction client type the generated hooks declare (`_partials/tx_type.ts.jinja2`). */
export type Tx = Omit<PrismaClient, '$connect' | '$disconnect' | '$on' | '$transaction' | '$use' | '$extends'>;

type TransactionClient = Prisma.TransactionClient;

type TransactionStore = {
  tx: TransactionClient;
  /** True only inside `joinTransaction`: a `runInTransaction` reached from here runs on `tx`. */
  joined: boolean;
  /** Post-commit work, run in order once the transaction that owns `tx` commits. */
  afterCommit: (() => Promise<void> | void)[];
};

const transactionStorage = new AsyncLocalStorage<TransactionStore>();

type TransactionOptions = { isolationLevel?: Prisma.TransactionIsolationLevel };

async function runAfterCommit(queue: TransactionStore['afterCommit']): Promise<void> {
  for (const job of queue) await job();
}

/**
 * Runs `fn` in a transaction: the joined one when called within `joinTransaction`, otherwise a new one.
 * Work registered with `afterCommit` inside a new transaction runs after it commits.
 */
export async function runInTransaction<T>(
  fn: (tx: TransactionClient) => Promise<T>,
  options?: TransactionOptions,
): Promise<T> {
  const store = transactionStorage.getStore();
  if (store?.joined) {
    if (options?.isolationLevel) {
      throw new Error(
        `This write needs its own ${options.isolationLevel} transaction and cannot join an outer one; call it outside joinTransaction.`,
      );
    }
    // The body runs on the outer tx; a service it calls without joinTransaction opens its own transaction again.
    return transactionStorage.run({ ...store, joined: false }, () => fn(store.tx));
  }
  const afterCommit: TransactionStore['afterCommit'] = [];
  const result = await prisma.$transaction(
    (tx) => transactionStorage.run({ tx, joined: false, afterCommit }, () => fn(tx)),
    options,
  );
  await runAfterCommit(afterCommit);
  return result;
}

/**
 * Runs `fn` inside the transaction `tx` (Issue #1502): every generated service write `fn` reaches, through
 * `lib/<entity>/checked.ts` or the service itself, runs on `tx` and rolls back with it.
 *
 * `tx` is normally the one a generated service passed to a hook; its post-commit work then waits for that
 * service's transaction to commit. For a `tx` from a hand-written `prisma.$transaction`, this function cannot
 * see the commit: the post-commit work runs when `fn` returns, before the outer transaction commits.
 *
 * Do not catch an error from `fn` and carry on: after a failed statement PostgreSQL refuses every further
 * statement of the transaction, so the outer write has to fail too.
 */
export async function joinTransaction<T>(tx: Tx | TransactionClient, fn: () => Promise<T>): Promise<T> {
  const store = transactionStorage.getStore();
  if (store && store.tx === tx) {
    return transactionStorage.run({ ...store, joined: true }, fn);
  }
  const afterCommit: TransactionStore['afterCommit'] = [];
  // The hook's `Tx` is the same object as the service's transaction client, typed without `$transaction`.
  const result = await transactionStorage.run({ tx: tx as TransactionClient, joined: true, afterCommit }, fn);
  await runAfterCommit(afterCommit);
  return result;
}

/** True within `joinTransaction`, where a service write runs on the caller's transaction. */
export function isInJoinedTransaction(): boolean {
  return transactionStorage.getStore()?.joined === true;
}

/**
 * Runs `job` once the write just made has committed: at once after a transaction of its own (the caller
 * awaits `runInTransaction` first), or when the outer transaction commits when the write joined one.
 */
export async function afterCommit(job: () => Promise<void> | void): Promise<void> {
  const store = transactionStorage.getStore();
  if (store?.joined) {
    store.afterCommit.push(job);
    return;
  }
  await job();
}

/** The client a read should use to see the rows of the joined transaction: its `tx`, or `prisma` outside one. */
export function currentDb(): TransactionClient {
  const store = transactionStorage.getStore();
  return store?.joined ? store.tx : prisma;
}
