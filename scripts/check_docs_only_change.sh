#!/bin/bash
# Scope check of the update-docs task type: passes only when every change on this branch is one that CI
# itself treats as docs-only (the `detect-changes` job, which skips the E2E jobs for such a diff).
#
# Usage:
#   bash scripts/check_docs_only_change.sh [--profile generator|consumer] [<base-ref>]
#     --profile generator  (default) app-generator's own list, as in .github/workflows/ci.yml
#     --profile consumer   a consumer repo's list, as in docs/consumer-commands/ci.yml; run it from the
#                          consumer's root: bash app-generator/scripts/check_docs_only_change.sh --profile consumer
#     <base-ref>           default origin/develop (not fetched). Pass HEAD to check only uncommitted and
#                          untracked changes, on a branch whose earlier commits passed their own task's
#                          gate (run it before committing; see docs/knowledge/update-docs-gate.md).
#
# Compares the merge base of HEAD and <base-ref> with the working tree, so committed, staged, unstaged and
# untracked (not ignored) files all count. Exit 0: docs-only. Exit 1: a change outside the list (printed), or
# the base cannot be resolved (fails closed). A docs-only task that fails here is an update-code task.
#
# The two pathspec lists below must stay identical to the `:(exclude...)` lines of the two CI files;
# code_generator/tests/test_docs_only_change.py checks that. See docs/knowledge/update-docs-gate.md.
set -euo pipefail

PROFILE=generator
BASE=origin/develop
while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="${2:-}"; shift 2 ;;
    --profile=*) PROFILE="${1#--profile=}"; shift ;;
    -*) echo "check_docs_only_change: unknown option $1" >&2; exit 1 ;;
    *) BASE="$1"; shift ;;
  esac
done

# BEGIN generator pathspecs (.github/workflows/ci.yml detect-changes)
GENERATOR_EXCLUDES=(
  ':(exclude)docs/**'
  ':(exclude)README.md'
  ':(exclude)README_ja.md'
  ':(exclude)CHANGELOG.md'
  ':(exclude)CLAUDE.md'
  ':(exclude)LICENSE'
)
# END generator pathspecs
# Checked before the list above, as CI does: docs/consumer-commands/** is the gate and CI source distributed
# to every consumer, not documentation.
GENERATOR_NEVER_DOCS=('docs/consumer-commands')

# BEGIN consumer pathspecs (docs/consumer-commands/ci.yml detect-changes)
CONSUMER_EXCLUDES=(
  ':(exclude)docs/**'
  ':(exclude)spec/**'
  ':(exclude,glob)*.md'
  ':(exclude)README.md'
  ':(exclude)README_ja.md'
  ':(exclude)CHANGELOG.md'
  ':(exclude)AGENTS.md'
  ':(exclude)CLAUDE.md'
  ':(exclude)LICENSE'
  ':(exclude,glob)scripts/check_*'
  ':(exclude,glob)scripts/check-*'
  ':(exclude,glob)scripts/vercel-*.sh'
  ':(exclude,glob)scripts/gcp-*.sh'
)
# END consumer pathspecs
CONSUMER_NEVER_DOCS=()

case "$PROFILE" in
  generator) EXCLUDES=("${GENERATOR_EXCLUDES[@]}"); NEVER_DOCS=("${GENERATOR_NEVER_DOCS[@]}") ;;
  consumer) EXCLUDES=("${CONSUMER_EXCLUDES[@]}"); NEVER_DOCS=("${CONSUMER_NEVER_DOCS[@]+"${CONSUMER_NEVER_DOCS[@]}"}") ;;
  *) echo "check_docs_only_change: --profile must be generator or consumer, got '$PROFILE'" >&2; exit 1 ;;
esac

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

if ! git rev-parse --verify --quiet "${BASE}^{commit}" >/dev/null; then
  echo "check_docs_only_change FAILED: base ref '$BASE' not found (fails closed)." >&2
  echo "  Run 'git fetch origin', or pass the base: bash scripts/check_docs_only_change.sh <ref>" >&2
  exit 1
fi
MERGE_BASE="$(git merge-base HEAD "$BASE")"

# Changed paths (tracked against the merge base, plus untracked), limited by the given pathspecs.
changed() {
  { git diff --name-only "$MERGE_BASE" -- "$@"; git ls-files --others --exclude-standard -- "$@"; } | sort -u
}

offending=""
if [ "${#NEVER_DOCS[@]}" -gt 0 ]; then
  offending="$(changed "${NEVER_DOCS[@]}")"
fi
offending="$(printf '%s\n%s\n' "$offending" "$(changed . "${EXCLUDES[@]}")" | sed '/^$/d' | sort -u)"

if [ -n "$offending" ]; then
  echo "check_docs_only_change FAILED ($PROFILE profile, base $BASE): these changes are not docs-only for CI:" >&2
  printf '%s\n' "$offending" | sed 's/^/  /' >&2
  echo "  CI runs the full suite for them, so this is not an update-docs task: use /update-code." >&2
  exit 1
fi

echo "check_docs_only_change: OK ($PROFILE profile, base $BASE): every change is docs-only."
