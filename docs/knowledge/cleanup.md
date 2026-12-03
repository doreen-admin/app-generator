# Cleanup — removing generated files

`code_generator/cleanup.py` removes files that the generator produced. Run
it when you want to wipe a generated output tree or when you have changed
the schema and need old generated files to disappear.

`cleanup.py` must be pointed at the **built** schema
(`code_generator/.generated/json_schema.yaml`, the same file `generate.py`
consumes), not the hand-authored `code_generator/json_schema.yaml` — the
Stage-4 raw/view split synthesizes the `__`-prefixed raw entities
`extract_entities()` needs, and the hand-authored schema lacks them. Passing
a missing or wrong-shaped schema fails fast with an actionable error instead
of silently cleaning up nothing. The `npm run cleanup` / `npm run
cleanup:all` scripts build it automatically:

```bash
# Preferred — builds the schema, then runs cleanup with the safe defaults below
npm run cleanup       # --prune-orphans --keep-stubs
npm run cleanup:all   # --prune-orphans (stubs deleted too — full clean-slate)

# Direct invocation (schema must already be built)
python3 code_generator/build_user_schema.py code_generator/json_schema.yaml prisma/schema.prisma \
  --out code_generator/.generated/json_schema.yaml
python3 code_generator/cleanup.py code_generator/.generated/json_schema.yaml .
python3 code_generator/cleanup.py code_generator/.generated/json_schema.yaml . --keep-stubs
python3 code_generator/cleanup.py code_generator/.generated/json_schema.yaml . --prune-orphans
```

---

## Order matters: `cleanup` → `generate-code`, not the reverse

Running `cleanup` *immediately* after `generate-code` deletes every
just-written file: manifest-driven deletion only checks that a file's bytes
still hash-match the recorded value, and a file generated seconds ago always
does. `cleanup.py` detects this — when `.generated-manifest.json` is younger
than 60 seconds it prints a WARNING and pauses 3 seconds (Ctrl-C to abort)
before continuing; it does not block, since some automation may legitimately
chain the two on purpose. If you didn't mean to, this is your window to
cancel.

---

## How default cleanup works

### 1. Manifest-driven deletion (primary path)

When `generate-code` runs it writes a `.generated-manifest.json` file in the
output root. Each entry records the relative file path and a SHA-256 hash of the
content at generation time. Cleanup reads this manifest and deletes every listed
file — **only when the file's current bytes still hash to the recorded value**.
If you have edited a file since it was generated, the hash no longer matches and
cleanup preserves the file.

After all listed files are removed, cleanup deletes the manifest itself.

`lib/site-config.ts` and `app/[locale]/@sidebar/page.tsx` are **never in the
manifest** and are never deleted outright — cleanup strips only the
generator-injected nav entries from them, preserving any surrounding content
you wrote by hand.

`messages/*.json` (`en.json`, `ja.json`, ...) is handled differently: cleanup
does **not touch it at all**, not even at the entry level. It carries
human-translated content, and cleanup has no way to distinguish "entity
genuinely removed from the project" from "this run also happens to be tearing
down an unrelated temp fixture" — deleting by current-schema-membership
previously wiped translations wholesale. `generators_i18n.py`'s own
`_update_json` already treats these files as append-only (never removes an
existing key); `cleanup.py` honors the same invariant by leaving them alone
entirely.

### 2. Schema-derived fallback (legacy)

When no manifest is present (trees generated before manifests existed), cleanup
re-derives expected file paths from the current schema and deletes them
directly. This is best-effort: path drift between generator versions can leave
files behind or, in theory, delete a file that was moved to a new location.

The manifest path is always preferred; the fallback is a safety net for old trees.

---

## What cleanup preserves

| Mechanism | Files affected | How it works |
|-----------|---------------|-------------|
| **Hash guard** (manifest mode) | All manifest-listed files | File is kept when `sha256(on-disk) ≠ sha256(recorded)` — any edit, even reformatting, keeps the file. |
| **`AUTO-GENERATED` marker check** | Schema-global files (e.g. `lib/dashboard/catalog.ts`) | File is deleted only when the first five lines contain `AUTO-GENERATED`. Strip that header to keep your fork. |
| **`--keep-stubs` flag** | `lib/<entity>/service_validation.ts`, `components/<entity>/form_validation.ts` | These stubs are skipped when `--keep-stubs` is passed — useful if you have not yet customized them but do not want to lose an empty file you rely on. |
| **Permanent write-once hook stub (never swept)** | `lib/<entity>/service_after_create.ts` and its seven siblings (`service_after_update.ts`, `service_after_delete.ts`, `service_validation_delete.ts`, `service_after_submit.ts`, `service_before_approve.ts`, `service_before_reject.ts`, `service_before_withdraw.ts`), plus `service_validation_custom.ts` | None of these are ever deleted by cleanup, even under `--prune-orphans` on an orphaned entity — a hand-customized copy is indistinguishable from a pristine one without re-rendering it per entity, unlike the true boilerplate stubs above. |
| **`HANDWRITTEN_ALLOWLIST`** | Files listed in `cleanup.HANDWRITTEN_ALLOWLIST` | Never deleted by `--prune-orphans`, regardless of schema state. |

---

## Orphan files — what they are and why they linger

An **orphan** is a generated file whose entity no longer appears in the current
schema. For example: you had entity X in the schema, ran `generate-code`, then
removed entity X from the schema and ran `generate-code` again. The second run
writes a new manifest that does not mention X's files; X's files are therefore
invisible to default cleanup and remain on disk.

This is **intentional**. The generator's docstring states the design goal: the
regular cleanup pass knows only about today's entities, so prior-schema
artefacts linger until you explicitly sweep them. This prevents accidental mass
deletion if you run cleanup in the wrong state.

To remove orphan boilerplate, use `--prune-orphans`.

---

## `--prune-orphans` — sweeping stale entity boilerplate

`--prune-orphans` runs an additional scan after the regular cleanup pass. It
looks for generator-shaped directories and files that no longer correspond to
any entity in the current schema, then deletes them.

### What it sweeps

| Path pattern | Detection signal | Notes |
|-------------|-----------------|-------|
| `lib/<entity>/types.ts`, `getters.ts`, `actions.ts`, `service.ts`, `chart-getters.ts` | Presence of `types.ts` or `getters.ts` in the directory | Identifies an entity lib dir; system lib dirs lack these names and are skipped. |
| `lib/<entity>/service_validation.ts` | Same detection; skipped if `--keep-stubs` | |
| `components/<entity>/FormUpsert.tsx`, `FormView.tsx` | Presence of `FormUpsert.tsx` or `FormView.tsx` | |
| `components/<entity>/form_validation.ts` | Same detection; skipped if `--keep-stubs` | |
| `components/<entity>/column_def.tsx` | Any components dir not in schema, or entity whose children list is now empty | |
| `cypress/support/<entity>/*.ts` | Entity dir not in schema; `AUTO-GENERATED` marker required | |
| `app/[locale]/docs/<entity>/page.mdx` | Entity dir not in schema | |
| `docs/generated/<entity>.md` | Stem not in schema | |

Pages, API routes, flat Cypress specs and the conditionally generated component
files are swept with extra guards, because they sit beside hand-written files:

| Path pattern | Detection signal | Notes |
|-------------|-----------------|-------|
| `components/<entity>/SplitActionSection.tsx`, `ImportModal.tsx`, `InlineCreateDialog.tsx` | Same detection as `FormUpsert.tsx` above | Removed with the other component files so the directory can be removed; any other file keeps the directory. |
| `components/<entity>/<Entity>BridgeGrid.tsx` | Carries the generated header (no-manifest fallback; a manifest lists it) | Left by the earlier x-bridge child pages (an x-bridge child has no screens since Issue #1453); swept whatever the schema says. A copy without the header is kept. |
| `app/[locale]/<entity>/page.tsx`, `chart/page.tsx`, `new/page.tsx`, `edit/[id]/page.tsx`, `view/[id]/page.tsx` | Directory not in schema, not a reserved route (`docs`, `dashboard`, `register`, `login`, `setting`, `auth`), and `lib/<entity>/` is either an orphan in the same run or already gone | A file is deleted only if it imports `@/lib/<entity>/`; only the generator's file names are considered. |
| `app/api/<entity>/route.ts`, `[id]/route.ts`, `bulk/route.ts` | Same as the pages above | Same import check. |
| `cypress/e2e/<entity>.cy.ts`, `e2e/api/<entity>.cy.ts`, `e2e/api/<entity>_reservation_gen.cy.ts`, `e2e/mobile/<entity>.cy.ts` | Stem not in schema; `AUTO-GENERATED` marker required | Specs without the marker, and schema-wide specs whose name starts with `_`, are kept. |

Built-in routes that are not schema entities (for example `audit_log`) are listed
in `HANDWRITTEN_ALLOWLIST` and are never deleted.

### What it does NOT sweep

Any other file in an orphan entity's page or route directory (for example a
hand-written `route.test.ts`, or a page that does not import its entity's lib
module). The directory is then left in place; delete those files by hand.

---

## When to use `--prune-orphans`

`npm run cleanup` and `npm run cleanup:all` both pass `--prune-orphans` by
default, so routine use already sweeps stale `lib/<entity>/` and
`components/<entity>/` boilerplate left behind by a schema change — you do
not need to pass it yourself when using the npm scripts. It matters mainly
for **direct** `cleanup.py` invocation, where it must be passed explicitly
after removing an entity from the schema and regenerating.

---

## Symptom analysis: boilerplate remaining after schema change

**Symptom:** after removing an entity from the schema, running `generate-code`,
and then running `cleanup.py` **without `--prune-orphans`** (e.g. a direct
invocation, or an npm script predating the current defaults), per-entity
files such as `lib/<entity>/types.ts` or `components/<entity>/FormUpsert.tsx`
still exist on disk.

**Root cause:** this is **designed behavior** — the regular (non-orphan-pruning)
cleanup pass only deletes files it knows about from the current manifest or
schema. Orphan files from removed entities are outside that scope.

**Conclusion: [A] — designed behavior, not a bug.**

**Advice:** `npm run cleanup` / `npm run cleanup:all` already pass
`--prune-orphans` by default, so this symptom should not occur via the npm
scripts. For a direct `cleanup.py` invocation, always follow a schema entity
removal with:

```bash
python3 code_generator/cleanup.py code_generator/.generated/json_schema.yaml . --prune-orphans
```

This sweeps `lib/<entity>/`, `components/<entity>/`, the generated pages and
routes (`app/[locale]/<entity>/`, `app/api/<entity>/`) and the flat Cypress specs
for any entity that no longer exists in the schema. Hand-written files in those
directories are kept; see "What it sweeps".
