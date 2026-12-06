// @vitest-environment node
import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const setup = require('./worktree-setup.js') as {
  parseEnv: (text: string) => Record<string, string>;
  pickSlot: (current: number, used: number[]) => number;
  composeName: (...parts: string[]) => string;
  computeValues: (base: Record<string, string>, slot: number, dir: string) => Record<string, string>;
  mergeLocalEnv: (existing: string, values: Record<string, string>) => string;
};

const SCRIPT = path.resolve(__dirname, 'worktree-setup.js');
const BASE_ENV = [
  'PORT=3000',
  'POSTGRES_PORT=5432',
  'POSTGRES_DB=my_next_test',
  'REDIS_PORT=6379',
  'DATABASE_URL="postgresql://postgres:postgres@localhost:5432/my_next_test"',
  'NEXTAUTH_URL="http://localhost:3000"',
  'REDIS_URL="redis://localhost:6379"',
  'COMPOSE_PROJECT_NAME=app-generator-test',
  '',
].join('\n');

describe('worktree-setup helpers', () => {
  it('offsets ports and URLs by slot from the .env.test defaults', () => {
    const values = setup.computeValues(setup.parseEnv(BASE_ENV), 2, '/w/Feature.Branch');
    expect(values).toEqual({
      WORKTREE_SLOT: '2',
      PORT: '3020',
      POSTGRES_PORT: '5452',
      REDIS_PORT: '6399',
      DATABASE_URL: 'postgresql://postgres:postgres@localhost:5452/my_next_test',
      NEXTAUTH_URL: 'http://localhost:3020',
      REDIS_URL: 'redis://localhost:6399',
      COMPOSE_PROJECT_NAME: 'app-generator-test-wt2-feature-branch',
    });
  });

  it('keeps an existing slot and otherwise takes the smallest free one above 0', () => {
    expect(setup.pickSlot(3, [1, 3])).toBe(3);
    expect(setup.pickSlot(0, [0, 1, 2, 4])).toBe(3);
    expect(setup.pickSlot(0, [])).toBe(1);
  });

  it('produces valid Docker Compose project names', () => {
    expect(setup.composeName('App', 'wt1', '__My Branch!!')).toBe('app-wt1-__my-branch');
    expect(setup.composeName('-x', 'wt1', 'y-')).toBe('x-wt1-y');
  });

  it('replaces only the managed keys and keeps other lines', () => {
    const values = { WORKTREE_SLOT: '1', PORT: '3010' };
    const once = setup.mergeLocalEnv('AUTH_SECRET=s\nPORT=3000\n# note\n', values);
    expect(once).toContain('AUTH_SECRET=s');
    expect(once).toContain('# note');
    expect(once.match(/^PORT=/gm)).toHaveLength(1);
    expect(once).toContain('PORT=3010');
    // Idempotent: a second merge gives the same file.
    expect(setup.mergeLocalEnv(once, values)).toBe(once);
  });
});

describe('worktree-setup in a real git repository', () => {
  let root: string;
  let main: string;

  const git = (cwd: string, ...args: string[]) => execFileSync('git', args, { cwd, encoding: 'utf8' });
  const run = (cwd: string) =>
    spawnSync(process.execPath, [SCRIPT], {
      cwd,
      encoding: 'utf8',
      env: { ...process.env, ORCA_WORKTREE_PATH: '' },
    });
  const localEnv = (dir: string) => setup.parseEnv(readFileSync(path.join(dir, '.env.test.local'), 'utf8'));

  beforeEach(() => {
    root = realpathSync(mkdtempSync(path.join(tmpdir(), 'worktree-setup-')));
    main = path.join(root, 'main');
    execFileSync('git', ['init', '-q', main]);
    writeFileSync(path.join(main, '.env.test'), BASE_ENV);
    writeFileSync(path.join(main, '.gitignore'), '.env*.local\n');
    git(main, 'add', '.');
    git(main, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'init');
    writeFileSync(path.join(main, '.env.test.local'), 'AUTH_SECRET=secret\n');
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
  });

  it('leaves the main checkout unchanged', () => {
    const result = run(main);
    expect(result.status).toBe(0);
    expect(readFileSync(path.join(main, '.env.test.local'), 'utf8')).toBe('AUTH_SECRET=secret\n');
  });

  it('gives each worktree its own slot, ports and compose project, and keeps the slot on re-run', () => {
    const wt1 = path.join(root, 'alpha');
    const wt2 = path.join(root, 'beta');
    git(main, 'worktree', 'add', '-q', wt1);
    git(main, 'worktree', 'add', '-q', wt2);

    expect(run(wt1).status).toBe(0);
    expect(run(wt2).status).toBe(0);
    expect(run(wt1).status).toBe(0); // re-run keeps slot 1

    const a = localEnv(wt1);
    const b = localEnv(wt2);
    // .env.test.local was copied from the main checkout, so the secret is there.
    expect(a.AUTH_SECRET).toBe('secret');
    expect(b.AUTH_SECRET).toBe('secret');
    expect([a.WORKTREE_SLOT, b.WORKTREE_SLOT]).toEqual(['1', '2']);
    expect([a.PORT, b.PORT]).toEqual(['3010', '3020']);
    expect([a.POSTGRES_PORT, b.POSTGRES_PORT]).toEqual(['5442', '5452']);
    expect([a.REDIS_PORT, b.REDIS_PORT]).toEqual(['6389', '6399']);
    expect(a.COMPOSE_PROJECT_NAME).toBe('app-generator-test-wt1-alpha');
    expect(b.COMPOSE_PROJECT_NAME).toBe('app-generator-test-wt2-beta');
    expect(readFileSync(path.join(wt1, '.env.test.local'), 'utf8').match(/^WORKTREE_SLOT=/gm)).toHaveLength(1);
    // The main checkout is never touched.
    expect(readFileSync(path.join(main, '.env.test.local'), 'utf8')).toBe('AUTH_SECRET=secret\n');
  });

  it('keeps a .env.test.local the worktree already has (copied by Orca) and does not overwrite it from main', () => {
    const wt = path.join(root, 'delta');
    git(main, 'worktree', 'add', '-q', wt);
    writeFileSync(path.join(wt, '.env.test.local'), 'AUTH_SECRET=own\nPORT=3000\n');
    rmSync(path.join(main, '.env.test.local'));
    const result = run(wt);
    expect(result.status).toBe(0);
    expect(result.stderr).not.toContain('does not exist');
    const env = localEnv(wt);
    expect(env.AUTH_SECRET).toBe('own');
    expect(env.PORT).toBe('3010');
    expect(readFileSync(path.join(wt, '.env.test.local'), 'utf8').match(/^PORT=/gm)).toHaveLength(1);
  });

  it('writes the values even when the main checkout has no .env.test.local', () => {
    rmSync(path.join(main, '.env.test.local'));
    const wt = path.join(root, 'gamma');
    git(main, 'worktree', 'add', '-q', wt);
    const result = run(wt);
    expect(result.status).toBe(0);
    expect(result.stderr).toContain('AUTH_SECRET');
    expect(existsSync(path.join(wt, '.env.test.local'))).toBe(true);
    expect(localEnv(wt).PORT).toBe('3010');
  });
});
