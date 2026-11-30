# update-docs — consumer Completion gate (canonical)

Canonical text for the `## Completion gate` section of `update-docs.md` in
consumer repos generated from this repo (app-generator). Consumer repos
hold a thin reference to this file instead of a standalone copy — see
`docs/knowledge/consumer-commands-canonical-source.md`. Why this gate is
enough: `docs/knowledge/update-docs-gate.md`.

**Scope**: only paths that this consumer's own CI (`.github/workflows/ci.yml`,
a copy of `app-generator/docs/consumer-commands/ci.yml`) treats as
docs-only, so CI skips its E2E job for them: `docs/**`, `spec/**`,
top-level `*.md` (README, CHANGELOG, `AGENTS.md`, `CLAUDE.md`, ...),
`LICENSE`, and the `scripts/check_*`, `scripts/check-*`,
`scripts/vercel-*.sh`, `scripts/gcp-*.sh` files. Anything else —
`prj/**`, `.claude/**`, `.codex/**`, `.github/**`, the `app-generator`
submodule pointer, `package.json` — is an `update-code` task, because CI
runs the full suite for it.

Required, in this order:

1. `bash app-generator/scripts/check_docs_only_change.sh --profile consumer`
   — every change on this branch (committed, uncommitted and untracked,
   against `origin/develop`; pass another base ref as the last argument)
   is on the consumer CI's docs-only list. A failure means this is not an
   update-docs task: switch to `update-code` and run its gate. Fails
   closed when the base ref cannot be resolved (`git fetch origin` first).
   On a branch that already carries code commits which passed their own
   task's gate, pass `HEAD` as the base ref **before committing** to check
   only this task's uncommitted and untracked changes, and name the earlier
   commits relied on in the report (see app-generator's
   `docs/knowledge/update-docs-gate.md`).

Nothing else is required: app-generator's tests do not read a consumer's
files, the consumer has no tests of its own that read its documentation,
and the build, lint, Cypress and audit steps of the other task types have
no docs-only input.

**KEEP LOCAL**: a consumer that has its own check reading documentation
(for example a README.md / README_ja.md sync check) lists it in its own
`update-docs.md` as step 2, so it is not lost when this file changes.
