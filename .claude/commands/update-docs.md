---
description: Update documentation only (docs/knowledge, README, CHANGELOG, CLAUDE.md) — docs-only scope check + pytest + README sync gate.
argument-hint: <change description>
---

This is an **update-docs** task. Read CLAUDE.md before starting.

Minimum docs to read before starting:
- CLAUDE.md
- `docs/knowledge/update-docs-gate.md` (what counts as docs-only, and why this gate is enough)
- The `docs/knowledge/` files being changed, and any code they describe (docs must match the code)

Task: $ARGUMENTS

## Scope

Only paths that this repo's CI treats as docs-only (`.github/workflows/ci.yml`, `detect-changes` job):
`docs/**` except `docs/consumer-commands/**`, `README.md`, `README_ja.md`, `CHANGELOG.md`, `CLAUDE.md`,
`LICENSE`.

Not in scope — use `/update-code` instead: `AGENTS.md`, `.claude/**`, `.codex/**`, `.github/**`,
`docs/consumer-commands/**` (the gate and CI source distributed to consumers), `scripts/**`, and anything
else. CI runs the full suite for those, so the local gate must too.

If the docs change shows that code or a generator is wrong, the fix is a separate task of its own type —
or switch this task to that type and announce it (its gate replaces this one).

## Common rules

1. Follow the docs (`docs/knowledge/` is the source of truth). When a doc you edit contradicts the code,
   check which one is wrong before editing: a doc changed to describe a bug is worse than a stale doc.
2. If you discover a new rule or useful skill, update the rule/skill documentation (`learning-observer`).
3. A README.md change needs the matching README_ja.md change in the same task, and vice versa
   (`readme-bilingual-sync` skill, `docs/knowledge/readme-en-ja-sync-gate.md`).

## Completion gate

Steps (run them in the **Run order** below):

1. `npm run check:docs-only` — every change on this branch (committed, uncommitted and untracked,
   against `origin/develop`; pass another base as `npm run check:docs-only -- <ref>`) is on CI's
   docs-only list. A failure means this is not an update-docs task: switch to `/update-code` and run its
   gate. Fails closed when the base ref cannot be resolved (`git fetch origin` first).
   On a branch that already carries code commits which passed their own task's gate, run
   `npm run check:docs-only -- HEAD` **before committing** to check only this task's uncommitted and
   untracked changes, and name the earlier commits relied on in the report. See
   `docs/knowledge/update-docs-gate.md` "Docs-only edits on a branch that already carries code commits".
2. `npm run test:pytest` — several pytest modules read documentation (`CLAUDE.md`, and tables in
   `docs/knowledge/`); the list is in `docs/knowledge/update-docs-gate.md`. Run the whole suite, not
   only those modules, so a module added later is not missed.
3. `npm run check:readme-sync` — fails closed if this branch's diff touches README.md without also
   touching README_ja.md (or vice versa). It only proves both were touched; bring the content in line
   before this step.

### Run order

Run the steps in this order, not in the order of their numbers (Issue #1451). Cheap checks come first, so their
failures show within minutes. `scripts/gate_plan.py` reads the `- Phase` lines; every step above appears in
exactly one of them.

- Phase 0 (cheap; run every one even after a failure): 1, 3
- Phase 1: 2

- **Run every step through the ledger**: `python3 scripts/gate_plan.py run update-docs <step>` runs the step's command
  and records the work tree it passed on. Before lint it runs `npm run cleanup` when generated output is present.
  For the named-specs step, pass the specs: `python3 scripts/gate_plan.py run update-docs <step> <spec> ...`.
- **Re-verification after a fix**: `python3 scripts/gate_plan.py plan update-docs` lists the steps that must run
  again. A step carries over its earlier pass only when no file it reads changed since that pass. The script
  decides this from the changed paths, not the agent, and an unknown path makes every step run again. This is
  the one exemption from the unconditional-step rule below, and it is machine-checked. See
  `docs/knowledge/gate-reverification.md`.
- **After a failure**: run every Phase 0 step even if one fails. In a later phase, skip a step whose `needs`
  failed or was skipped (report it as blocked), and keep running the others. After a failure of a step that
  the plan marks "stops later phases", run no step of a later phase. Stop at once on an environmental failure.
  `.claude/agents/gate-runner.md` §4 has the rule.
- **A fix ends the run**: one step runs at a time, and a step whose inputs change while it runs counts for
  nothing. Before the first edit of a fix, end a running gate with `python3 scripts/gate_plan.py stop` (the
  `guard-gate-run` hook blocks editing a file the running step reads), then run the steps
  `python3 scripts/gate_plan.py plan update-docs` lists, in run order: `run` refuses (exit 75) a step while an earlier
  one has no result on the new tree, except the step that failed, which may be re-checked on its own first.
  See `docs/knowledge/gate-reverification.md` "A gate run and a fix".

Not run, and why (see `docs/knowledge/update-docs-gate.md`): lint (ESLint does not lint `.md`), vitest
and Cypress (no spec reads `docs/knowledge`, README, CHANGELOG or CLAUDE.md), build, `check:generated`,
`check:security-matrix`, `check:handwritten-routes` and the audits (no input of theirs is a docs-only
path). CI's lint, unit-test, pytest and audit jobs still run on the push, and only its E2E jobs are
skipped — for exactly the paths step 1 allows.
