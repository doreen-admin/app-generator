# Opt-in schema features in the mandatory gate

An opt-in schema feature (`x-approval`, `x-splittable`, `x-state-machines`, `x-server-value`, ...) is only tested by
the mandatory gate when a schema the gate builds declares it. The default schema declares few of them, so each feature
needs an entity in a fixture that a gate step builds and runs. Before Issue #1120, several features had none: the gate
passed although their generated code never compiled or ran. Adding them showed what that hid. A Stage-4 `x-bridge`
child failed validation, and a bridge child's generated create path did not compile and did not check the chosen
parent's organization. Issue #1453 rebuilt `x-bridge` with the child as part of its parents; the security fixture
declares one (`sx_memo`).

## The rule

Every schema key the generator reads is declared in at least one schema that a mandatory gate step builds. If it is
not, it has an entry with a reason in `code_generator/optin_feature_coverage_allowlist.yaml`.

`code_generator/tests/test_optin_feature_fixture_coverage.py` checks this mechanically. It runs in `npm run test:pytest`,
which is step 2 of every code gate. It takes:

- **the keys**: every quoted `x-...` string in the generator modules, `code_generator/*.py`;
- **the gate-run schemas**:
  - the default `code_generator/json_schema.yaml`, which `test:e2e:build` builds;
  - the `json_schema.yaml` of every fixture directory named by a fixture gate step of
    `.claude/commands/update-generator.md`. The steps are read through `scripts/gate_plan.py`, then `package.json`,
    then the non-comment lines of the gate script itself. A step the gate runs only on a condition does not count: the
    path-triggered mobile Playwright suite and named specs are such steps;
- **covered** means that the key appears as a mapping key anywhere in one of those schemas.

It fails on:

- a key that is neither covered nor in the allowlist;
- an allowlist entry whose key is now covered, or that the generator no longer reads (a stale entry).

A fixture that only pytest reads (for example `create_inline_gate`, `state_transition_convergence_gate`) does not
count. Pytest checks the generated text, but it never compiles or runs the app.

## Adding a feature or a key

When a generator change reads a new schema key:

1. Add an entity using it to a gate-run fixture. The default home is
   `code_generator/tests/fixtures/security_matrix_e2e_gate/` (step 14f): an entity there runs through the generated
   API specs, the security matrix and `check:security-matrix`. Give it organization scope and `api: true`,
   `test: true`, like its neighbours.
2. In `scripts/check_security_matrix_e2e_gate_fixture.sh`, add a line to `generated_marks` that names a file and a
   string only the feature's generated code contains. Also add the entity's operations to the manifest's
   `expected` operations. Then a later change cannot silently stop generating the feature for the fixture.
3. A top-level key (such as `x-state-machines`) also needs `scripts/compose_child_datagrid_e2e_fixture.py` to merge
   it into the default schema of the gate's copy.
4. Use the allowlist only for a key that is not written by a schema author, or for a feature whose generated code is
   known to be broken. Each entry gives the reason and the issue that removes it.

A file a fixture key points at can use a path relative to the app root, because the gate builds a copy of the
whole working tree there. The security fixture's state machine, for example, is
`code_generator/tests/fixtures/security_matrix_e2e_gate/state_machines/sx_order_status.mmd`.

## What the security fixture covers (Issue #1120)

| Key | Entity | Mark checked in the generated output |
|---|---|---|
| `x-state-machines` | `sx_order.status` | `lib/state_transitions.ts` names `sx_order` |
| `x-readonly` | `sx_order.note` | the REST route refuses `note` |
| `x-readonly-fields` | `sx_order` (`reference_code`) | the REST route refuses `reference_code` |
| `x-server-value` | `sx_order.requester_id` (delegable with `delete`) | the service reports `_serverValueOverrides` |
| `x-autocomplete-context` | `sx_task.assignee_id` (`[sx_account_id]`) | the `sx_task` form's user picker sends `formValues` |
| `x-enum-namespace` | `sx_order.status` (`SxOrderState`) | `messages/en.json` has the `SxOrderState` namespace |

The approval, splitting, invalidation, attachment, comment and `x-filter-values` entities were already there; see
[security-test-matrix.md](security-test-matrix.md).

## Known gaps

The allowlist states each one with its reason. As of Issue #1120 they are:

- **Keys that are not written by a schema author.** `x-decimal-precision`, `x-decimal-scale` and `x-parent-fk` are
  derived by the schema pipeline. `x-leak-canary-actor` is an HTTP header name.
- **`x-reservation`.** Only in the path-triggered mobile fixture.
- **`x-scheduled-task`, the entity-level form.** Only in a pytest-only fixture.
- **`x-approval-lines`, `x-ledger-entities` and `x-ledger-source`.** These are consumer-domain configuration.
- **`x-cloud`.** Deployment configuration, not part of the app the gate runs.
