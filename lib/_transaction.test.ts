// lib/_transaction.ts (Issue #1502): a service write reached through joinTransaction runs on the caller's
// transaction, rolls back with it, and its post-commit work waits for the caller's commit.
import { beforeEach, describe, expect, it, vi } from 'vitest';

type Row = { table: string; id: string };

// A stand-in for prisma: $transaction gives each callback a client of its own whose writes become visible in
// `committed` only when the callback resolves; a throw discards them.
const { db } = vi.hoisted(() => {
  const committed: Row[] = [];
  let txCount = 0;
  const makeTx = (pending: Row[]) => ({
    _id: ++txCount,
    write: (row: Row) => pending.push(row),
  });
  const prisma = {
    write: (row: Row) => committed.push(row),
    $transaction: vi.fn(async (fn: (tx: unknown) => Promise<unknown>) => {
      const pending: Row[] = [];
      const result = await fn(makeTx(pending));
      committed.push(...pending);
      return result;
    }),
  };
  return { db: { committed, prisma } };
});
vi.mock('@/lib/prisma', () => ({ default: db.prisma }));

import { afterCommit, currentDb, isInJoinedTransaction, joinTransaction, runInTransaction } from './_transaction';

type FakeTx = { write: (row: Row) => void };

const events: string[] = [];

// The shape of a generated add<Entity>: write and hook inside runInTransaction, then the post-commit work.
async function addRow(table: string, id: string, hook?: (tx: FakeTx) => Promise<void>): Promise<void> {
  await runInTransaction(async (tx) => {
    (tx as unknown as FakeTx).write({ table, id });
    if (hook) await hook(tx as unknown as FakeTx);
  });
  await afterCommit(() => {
    events.push(`committed:${table}:${id}:${db.committed.some((r) => r.table === table && r.id === id)}`);
  });
}

beforeEach(() => {
  db.committed.length = 0;
  events.length = 0;
  db.prisma.$transaction.mockClear();
});

describe('joinTransaction from an after-hook', () => {
  it('commits the joined write with the parent and runs its post-commit work after that commit', async () => {
    await addRow('drill', 'd1', (tx) => joinTransaction(tx as never, () => addRow('user_stage_progress', 'p1')));

    expect(db.prisma.$transaction).toHaveBeenCalledTimes(1);
    expect(db.committed).toEqual([
      { table: 'drill', id: 'd1' },
      { table: 'user_stage_progress', id: 'p1' },
    ]);
    // Both jobs ran after the one commit, so each saw its row committed.
    expect(events).toEqual(['committed:user_stage_progress:p1:true', 'committed:drill:d1:true']);
  });

  it('rolls back the parent when the joined write fails, and runs no post-commit work', async () => {
    const failing = async () =>
      runInTransaction(async () => {
        throw new Error('validation failed');
      });
    await expect(addRow('drill', 'd1', (tx) => joinTransaction(tx as never, failing))).rejects.toThrow('validation failed');
    expect(db.committed).toEqual([]);
    expect(events).toEqual([]);
  });

  it('rolls back the joined write when the parent fails after it', async () => {
    await expect(
      addRow('drill', 'd1', async (tx) => {
        await joinTransaction(tx as never, () => addRow('user_stage_progress', 'p1'));
        throw new Error('later step failed');
      }),
    ).rejects.toThrow('later step failed');
    expect(db.committed).toEqual([]);
    expect(events).toEqual([]);
  });

  it('opens a transaction of its own without an explicit join, as before', async () => {
    await addRow('drill', 'd1', () => addRow('user_stage_progress', 'p1'));
    expect(db.prisma.$transaction).toHaveBeenCalledTimes(2);
    // The nested write committed on its own, before the parent.
    expect(db.committed[0]).toEqual({ table: 'user_stage_progress', id: 'p1' });
  });

  it('does not let a service called from the joined write join implicitly', async () => {
    await addRow('drill', 'd1', (tx) =>
      joinTransaction(tx as never, () => addRow('user_stage_progress', 'p1', () => addRow('audit', 'a1'))),
    );
    expect(db.prisma.$transaction).toHaveBeenCalledTimes(2);
  });

  it('refuses to join for a write that needs its own isolation level', async () => {
    await expect(
      addRow('drill', 'd1', (tx) =>
        joinTransaction(tx as never, () =>
          runInTransaction(async () => undefined, { isolationLevel: 'Serializable' as never }),
        ),
      ),
    ).rejects.toThrow(/cannot join an outer one/);
    expect(db.committed).toEqual([]);
  });

  it('reads through the joined transaction only inside the join', async () => {
    let inside: unknown;
    let insideFlag = false;
    await runInTransaction(async (tx) => {
      expect(currentDb()).toBe(db.prisma);
      await joinTransaction(tx, async () => {
        inside = currentDb();
        insideFlag = isInJoinedTransaction();
      });
      expect(inside).toBe(tx);
    });
    expect(insideFlag).toBe(true);
    expect(isInJoinedTransaction()).toBe(false);
    expect(currentDb()).toBe(db.prisma);
  });

  it('runs post-commit work when the join returns for a transaction it did not see open', async () => {
    const handWritten = { write: vi.fn() };
    await joinTransaction(handWritten as never, () => addRow('user_stage_progress', 'p1'));
    expect(db.prisma.$transaction).not.toHaveBeenCalled();
    expect(handWritten.write).toHaveBeenCalledWith({ table: 'user_stage_progress', id: 'p1' });
    expect(events).toEqual(['committed:user_stage_progress:p1:false']);
  });
});
