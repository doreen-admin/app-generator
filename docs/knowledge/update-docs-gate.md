# update-docs task type and its gate

A change that touches documentation only does not need the build, Cypress, vitest or lint steps of
`/update-code`: none of them reads a documentation file. The `update-docs` task type
(`.claude/commands/update-docs.md`; consumers: `docs/consumer-commands/update-docs.md`) runs only the
steps that can fail because of a docs change, and a machine-checked scope step proves the change really is
docs-only.

## What counts as docs-only

Exactly what CI's `detect-changes` job counts as docs-only — the paths for which CI skips its E2E jobs.
There are two lists, one per CI file, and `scripts/check_docs_only_change.sh` holds both:

| Profile | CI file | Docs-only paths |
|---|---|---|
| `generator` (this repo) | `.github/workflows/ci.yml` | `docs/**` except `docs/consumer-commands/**`, `README.md`, `README_ja.md`, `CHANGELOG.md`, `CLAUDE.md`, `LICENSE` |
| `consumer` | `docs/consumer-commands/ci.yml` | `docs/**`, `spec/**`, top-level `*.md` (so also `AGENTS.md`, `CLAUDE.md`), `README*.md`, `CHANGELOG.md`, `LICENSE`, `scripts/check_*`, `scripts/check-*`, `scripts/vercel-*.sh`, `scripts/gcp-*.sh` |

`code_generator/tests/test_docs_only_change.py` fails when a list in the script differs from the
`:(exclude...)` lines of its CI file, so changing one without the other is caught by pytest. To change what
counts as docs-only, change the CI file (see `docs/knowledge/ci-workflow-canonical-source.md` for the
reasoning behind each path) and the script together.

Paths deliberately **not** docs-only, even though they are Markdown: in this repo `AGENTS.md`,
`.claude/**` (commands, skills, agents) and `.codex/**` carry the gate definitions; and
`docs/consumer-commands/**` is the gate and CI source every consumer runs. CI runs the full suite for
them, so a change to them is an `update-code` task. Matching CI is the point: a local gate that skips
more than CI does is green while CI is red (`docs/knowledge/gate-exemption-must-be-machine-checkable.md`).

The script compares the merge base of `HEAD` and the base ref (default `origin/develop`) with the working
tree, and counts untracked files too, so commits already on the branch count. A docs edit on a branch that
also carries code commits is therefore not an update-docs task — the PR will run the full CI suite anyway.
It fails closed when the base ref cannot be resolved. It does not fetch: it compares against the local
`origin/develop`, so run `git fetch origin` first when that ref may be stale.

### Docs-only edits on a branch that already carries code commits

The default (branch against `origin/develop`) matches CI and is the gate. When the branch already carries
code commits that passed the gate of their own task, and this task only edits documentation, run the scope
step against `HEAD` instead:

```bash
npm run check:docs-only -- HEAD
```

The merge base of `HEAD` and `HEAD` is `HEAD`, so only this task's uncommitted and untracked changes are
checked. Conditions, all of which must hold:

- Run it **before committing** this task's edits. Edits already committed are outside the check, so a
  `HEAD` run after a commit proves nothing.
- Every earlier commit on the branch is one whose own task gate passed. The script cannot tell this; say
  which commits you relied on in the report.
- It does not change what CI does: the PR's diff still contains code, so CI runs its full suite for it.
  The `HEAD` run only decides which local gate this task needs.

## What reads documentation (and so stays in the gate)

| Check | Reads |
|---|---|
| `code_generator/tests/test_agent_instructions_security_section.py` | `CLAUDE.md`, `AGENTS.md` (security section; cited paths exist; raw-SQL rule matches `raw-sql-policy.md`) |
| `code_generator/tests/test_external_service_contracts.py` | `docs/knowledge/outbound-communications.md`, `docs/knowledge/external-service-security-contracts.md` |
| `code_generator/tests/test_asvs_coverage_table.py` | `docs/knowledge/security-asvs-coverage.md` |
| `code_generator/tests/test_egress_ledger.py` | the generated block of `docs/knowledge/data-egress-ledger.md` |
| `code_generator/tests/test_docs_only_change.py` | the two CI files (not docs, but keeps this gate honest) |
| `npm run check:readme-sync` | whether `README.md` and `README_ja.md` were both changed |

The gate runs all of pytest rather than these modules, so a module that starts reading a document later is
covered without editing the gate. No vitest or Cypress spec reads `docs/knowledge`, README, CHANGELOG or
CLAUDE.md (Cypress reads only the generated `docs/generated/openapi.json`), and `eslint.config.mjs` has no
Markdown configuration. Add a row here when a new check starts reading documentation; if that check is not
part of pytest, add it to the update-docs gate as well.

## Consumers

A consumer repo has no tests of its own that read its documentation, and app-generator's pytest does not
read a consumer's files. Its update-docs gate is the scope step with `--profile consumer`
(`bash app-generator/scripts/check_docs_only_change.sh --profile consumer`). A consumer that adds a check
reading its docs (for example a README sync script) adds it to its own thin `update-docs.md`.
