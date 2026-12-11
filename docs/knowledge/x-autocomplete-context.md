# `x-autocomplete-context` — narrow an FK picker by other fields of the same form

A many-to-one FK field normally offers every candidate the caller may read. When the right candidates
depend on another field of the same record (a ticket's assignee must be a party already on the ticket's
policy), declare that field with `x-autocomplete-context`. The generated form then sends the current
value of that field to the target entity's `autocomplete_filter.ts`, which decides how to narrow the
candidates.

The key only chooses *which values are sent*. The narrowing itself is hand-written code in the target's
`lib/{target}/autocomplete_filter.ts`; without such code the key changes the request but not the result.

## Declaring it

```yaml
ticket:
  properties:
    policy_id:
      type: string
      x-relationship: {type: many-to-one, target: policy, labelField: name}
    assignee_id:
      type: string
      x-relationship: {type: many-to-one, target: party, labelField: name}
      x-autocomplete-context: [policy_id]   # the key: a list of field names of `ticket`
```

- It sits on the FK property, beside `x-relationship` (not inside it).
- The value is a list of strings. Each string must be a property of the entity that declares the key (the
  entity whose form holds the picker), not of the relationship target.
- Each name must be a field whose current value the generated form keeps in React state: another FK
  picker, an enum, a boolean, a date and similar. A plain text or number input is held in a ref, not in
  state, so it cannot be named; validation rejects it (see [Validation](#validation)).
- It takes effect only on `many-to-one` FKs. On a `one-to-one` or `one-to-one_bridge` FK validation rejects the key.

## What changes in the generated output

Only the FK property that carries the key is affected. Every other field, and every entity that does not
declare the key, generates the same code as before.

| Path | Effect |
|------|--------|
| Create and edit form (`components/{entity}/FormUpsert.tsx`) | The picker's search call becomes `search{Target}Options(query, includeIds, 50, { callerEntity: '{entity}', formValues: { policy_id: policyId } })`. The search action is memoized on the context fields' current values, so changing one re-runs it. |
| Create and edit form, empty picker | The picker's initial candidate list is not the list fetched when the page loaded. The form keeps it in state, seeded from that fetch, and replaces it by calling the same search action with an empty query on mount and whenever a context value changes. A narrowed field therefore never offers the unfiltered default candidates before the user types, and a candidate outside the context cannot be picked from the default list. |
| Split action (`components/{entity}/SplitActionSection.tsx`) | Applies to an entity with `x-splittable` and a `quantityField`, when a field named in `perPartRequired` carries the key. `SplitActionSection` receives each context field as a prop, the detail view (`FormView.tsx`) passes the record's stored value for it, and the per-part picker searches with the same `callerEntity` and `formValues`. Without the key the picker searches with the query only. |

The REST route `GET /api/{target}/options` accepts a `context` parameter for every entity, whether or not
any schema declares the key (see [relation-picker-rest-route.md](relation-picker-rest-route.md)). The key
is not read by the route and changes nothing in it. The generated mobile app's relation pickers send it, built from the fields the key names: the form's current values on a create or edit screen, and the record's stored values in the split section.

The create and edit pages (`page_new`, `page_edit`) still fetch the first candidate list with
`{ callerEntity }` only; the form then replaces it as described above.

The key is not read for FK cells of an embedded child DataGrid, which build their own search call.

## Relationship to `autocomplete_filter.ts`

`lib/{target}/autocomplete_filter.ts` is a file generated once (never overwritten) for each entity. Its
`filterAutocompleteOptions(context)` returns a `where` fragment that `search{Target}Options()` ANDs
after the authorization scope and the text match, so it can only narrow:

```ts
export type AutocompleteFilterContext = {
  callerEntity?: string;               // the entity whose form hosts the picker
  formValues?: Record<string, unknown>; // the values named by x-autocomplete-context
};
```

`formValues` is client input and untrusted; use it only to narrow. A target filter reads the keys it
expects, for example:

```ts
export function filterAutocompleteOptions(context: AutocompleteFilterContext) {
  if (context.callerEntity !== 'ticket') return {};
  const policyId = context.formValues?.policy_id;
  if (typeof policyId !== 'string') return {};
  // Return a Prisma `where` fragment on the target model that keeps only the
  // candidates that belong with this policy.
  return { /* ... */ };
}
```

The stub returns `{}`. The same function serves the web picker and the REST route, so the narrowing is
identical on both. The list API has its own, separate `list_filter.ts`; see
[relation-picker-rest-route.md](relation-picker-rest-route.md#why-not-the-list-api) for how the two differ.

## The save does not check the context

The key narrows the picker only. `search{Target}Options()` runs the filter; the save path (Server Action,
REST create and update, CSV import) does not, so a request can still write a value the picker would not
offer, and so can the form: the form keeps a picked value when a context field changes, and only the
candidate list is refetched. A consumer whose rule needs the context to hold on save writes that check in
`lib/{entity}/service_validation_custom.ts` (`validateCustomRules()`; throw
`new AppError('VALIDATION', message, '<fk field>')` for a 422 with the field named).

The generator does not add the check by running the target's filter on save, because a filter often
expresses preference, not validity: "only active parties", "only approved versions" would then refuse
every unrelated edit of a record whose stored reference has since become inactive. The fixture's
`custom_validation/ac_run.ts` is an example of the hand-written check.

## The generated UI spec

The generated create, edit and required-field tests (`cypress/e2e/{entity}.cy.ts`) follow the key
(Issue #1494):

- **Fill order.** A form fill puts every field a picker's key names before that picker, transitively
  (plan, then version, then parameter set), whatever the declaration order; fields the key does not
  involve keep the form order. In a cycle (A names B, B names A) the member met first in form order is
  filled last. The minimal create (2.1) and the required-field tests (5.x) also fill an *optional* field
  a required picker names, so the picker searches with its context; 5.1 never refills the field it leaves
  out on purpose. The view-page checks still cover the required fields only.
- **Choose from what the picker shows.** Every foreign-key picker of the form (with or without the key:
  any target's `autocomplete_filter.ts` can narrow its picker) is filled with `cy.pickRelation(label,
  searchText, optionText)`. It types the prepared row's label and chooses it when the picker offers it,
  exactly as before. When the list has settled without it (at least 1.5 s after typing, no search
  running, the same options on two polls; at most the command timeout), it clears the text and chooses
  the first option the picker shows for an empty query; it fails with `pickRelation: no option offered for "<label>"` naming the
  filter, the context fields and the populate helper when there is none. The chosen label is remembered
  for the test, and the view-page check `cy.checkRelationField(label, expected)` expects it. The spec
  therefore no longer fails when the prepared label is not what the picker draws (the Cypress log
  names the fallback); the view-page check still compares the picker's label with the view's.
- The populate helper must create context and dependent rows that belong together (the version of the
  plan it created). It does so when the rows share a foreign key; a relation it cannot create (a
  many-to-many link) is added in `helper_custom.ts` `afterDependencies()`
  ([code-generation-custom-extensions.md](code-generation-custom-extensions.md#relations-among-the-dependency-rows-afterdependencies)).

Not covered yet (the label fixed at generation time is still expected; tracked in Issue #1496):
the list-row lookups and the 3.3 edit of an entity whose *primary display field* is a foreign key, the
foreign-key cells of an embedded child DataGrid, and the add dialogs of list children. The mobile UI
spec fills no form.

## Validation

`validate.py` checks the key on every FK property whose `x-relationship` type is `many-to-one`,
`one-to-one` or `one-to-one_bridge`. A failure stops generation with
`Schema validation failed — N error(s) must be fixed before generation can proceed:` and one line per
problem:

| Declared value | Result |
|----------------|--------|
| not a list, or a list with a non-string item (`policy_id`, `{a: 1}`, `[1]`) | `Definition 'ticket', property 'assignee_id': x-autocomplete-context must be a list of field name strings.` |
| a name that is not a property of the declaring entity | `Definition 'ticket', property 'assignee_id': x-autocomplete-context references field 'nope', which is not a property of 'ticket'.  formValues are pulled from this entity's own form state, not from the relationship target 'party'.` One line for each unknown name. |
| a name that is a plain text, number, decimal or `format: uri` property | `Definition 'ticket', property 'assignee_id': x-autocomplete-context references field 'name', whose generated form control keeps its value in a ref rather than React state (...)  Name a many-to-one FK, an enum, a boolean or a date field instead.` |
| the key on a `one-to-one` or `one-to-one_bridge` FK | `Definition 'ticket', property 'assignee_id': x-autocomplete-context only takes effect on a 'many-to-one' x-relationship; on 'one-to-one' the generated picker would ignore it.  Remove the key or make the relationship many-to-one.` |

Not checked, and accepted without error:

- the key on a property that has no `x-relationship` (it is ignored);
- an empty list `[]` (same output as no key);
- the FK field naming itself in its own list.

## When the key is absent

The picker searches with `search{Target}Options(query, includeIds)`: no `formValues`, and the form keeps
its initial list from the page load. `autocomplete_filter.ts` still runs, with an empty context.

## Checking the output

With the example schema (`policy_id` and `assignee_id` above), generating once with the key and once
without changes one file, `components/ticket/FormUpsert.tsx`: the `useEffect` import, the
`[assigneeIdInitialOptions, setAssigneeIdInitialOptions] = useState(...)` line in place of a `useMemo`, the
four-argument `searchPartyOptions` call, and the `useEffect` that calls `assigneeIdSearchAction('', [])`.
Adding `x-splittable: {quantityField: quantity, perPartRequired: [assignee_id]}` to `ticket` also changes
`FormView.tsx` and `SplitActionSection.tsx` as in the table above.

## Tests

- `code_generator/tests/test_validation_message_reason_and_context_filter.py` (class
  `TestContextFilteredAutocompleteInitialOptions`): a narrowed field refetches through its own search
  action on mount and when the context changes, still seeds from the page-load fetch, sets
  `uses_use_effect` only when a context field exists, and leaves an unfiltered relation unchanged.
- `code_generator/tests/test_autocomplete_context_ui_spec.py`: the generated spec's fill order (chain
  declared in reverse, optional context field of a required picker, cycle) and the `cy.pickRelation` /
  `cy.checkRelationField` commands.
- The child-datagrid-e2e-gate (`npm run test:child-datagrid-e2e-gate`) builds the fixture entity `ac_run`
  (`code_generator/tests/fixtures/child_datagrid_e2e_gate/`): a chain `ac_plan_id` -> `ac_version_id` ->
  `ac_param_id` declared in reverse order, hand-written filters (`custom_autocomplete_filter/`) that offer
  nothing without a context value, and a hand-written save rule (`custom_validation/ac_run.ts`). Its specs
  (Issue #1493):
  - `autocomplete_context.cy.ts`: no candidates before the context is chosen; every candidate of the chosen
    plan and none of another, in the initial list; the list replaced when the plan changes and emptied when
    it is cleared; the second link of the chain; text narrowing that never brings back an excluded item;
    the first 50 shown and the rest reached by text; a chosen value listed once, two records sharing a label
    both listed; one search request, carrying the plan, after typing stops; a version left over from the
    previous plan refused on save with a field error and nothing written; a consistent record saved.
  - `api/autocomplete_context_rest.cy.ts`: REST create and update refuse a version of another plan and a
    parameter set not linked to the version with 422, and write nothing.
  - the generated `ac_run.cy.ts` and `api/ac_run.cy.ts`, which pass only with the fill order, the context
    sent by the form and the link the fixture's `afterDependencies()` adds.

  Returning `{}` from the fixture's filters makes the narrowing examples fail; removing `formValues` from the
  generated search call makes them and the debounce example fail.
- The validation rejections above have no dedicated test.

## See also

- [relation-picker-rest-route.md](relation-picker-rest-route.md): the REST picker route and its `context` parameter.
- [code-generation-custom-extensions.md](code-generation-custom-extensions.md) and [architecture-overview.md](architecture-overview.md): the write-once extension stubs, including `autocomplete_filter.ts`.
- [same-entity-validation-socket.md](same-entity-validation-socket.md): a filter that reads `formValues` for a self-referencing relation.
- [schema-yaml-configuration.md](schema-yaml-configuration.md): the other field-level keys beside `x-relationship`.
