# List Search Panel: Multi-Column Sort, Multi-Field Filter and Search

## What this covers

Every generated entity list (`/{entity}`) has a panel above the grid (Desktop Web) or the cards
(Mobile Web) with:

- **Search.** A search box that matches the entity's trigram search columns ([list-panel-trigram-filter.md](list-panel-trigram-filter.md)). An entity with no such column has no search box.
- **Sort.** A sort panel with every sortable column. A tap on a column cycles ascending, descending
  and off. Several columns can be sorted at once; the order they were chosen in is their priority
  (the chip shows `↑ 1`, `↓ 2`, …).
- **Filter.** A filter panel with a control for every text, number, decimal, boolean and enum column
  and for each relation display column: a text box, or a chip per enum member or *Yes* / *No*.
  Every filtered field applies at once (AND). *Clear* resets the filters.

The panel is one hand-written component for every entity, `components/_standard/ListQueryPanel.tsx`.
It is not generated per entity: what it offers comes from a small spec the list page passes in.

This is the Web side of the same panel the Expo list has (see
[mobile-app.md](mobile-app.md#list-sort-filter-search-and-bulk-delete)); the two share their logic
(below). The panel does not change what the REST list accepts. Every scalar column can still be
sorted and filtered; narrowing the set is a separate piece of work.

## Why not the grid's own filter panel

`@mui/x-data-grid` (the MIT build) forces `disableMultipleColumnsFiltering` and
`disableMultipleColumnsSorting`, so its own header menu sorts and filters one column at a time. The
server never had that limit: `parsePageOpts()` reads `sort=a:asc,b:desc` and one `f.<field>=` per
field, `buildOrderBy()` makes one `orderBy` entry per sort item and `buildFilter()` ANDs one clause
per filter field (`lib/_pagination.ts`). The panel drives those parameters; it adds no dependency
and no `x-*` key.

## Shared logic: `lib/_list_query.ts`

Pure TypeScript (no React, DOM, `next/*` or UI library, and no imports at all). The Expo app gets a
byte-for-byte copy in `mobile/lib/_list_query.ts`, the same way it gets `submit_predicate.ts`
([shared-ui-hooks.md](shared-ui-hooks.md)). It holds everything the Web and the native panel must
agree on:

| Export | Meaning |
|---|---|
| `ListQuerySpec` | What one entity's panel offers: `fields` (`key`, `label`, `kind`, enum `options` and `optionLabels`), `sortKeys`, `filterKeys`, `searchKeys` |
| `ListQueryState` | What the user entered: `search`, `sort` (priority order), `filters` (text per field key) |
| `cycleSort(sort, key, multi)` | Ascending, then descending, then off. With `multi` the column joins the other sort columns; without it, it replaces them (the native list sorts one column at a time) |
| `setFilterValue`, `countActiveFilters` | Set or clear one field's filter, count the filtered fields |
| `toListQuery(state, spec)` | The REST list request: `{ sort, filter }`. Sort columns and filters the spec does not offer are dropped. The search text is sent as `search` and matches any of `searchKeys`; it applies together with the filters |
| `filterChoices(field, booleanLabel)` | The fixed choices of an enum or boolean field, or `null` for free text |

`lib/_list_query.test.ts` covers the module. `code_generator/tests/test_list_query_panel.py` checks
that the Expo copy is identical and that the native list builds its request through it.

## The spec: generated per list page

`page_list_context()` (`generators.py`, `_list_query_code()`) builds the `listQuery` prop from the
same data `getters.ts` renders `SORTABLE_FIELDS`, `FILTERABLE_FIELDS`, `FIELD_KINDS` and
`RELATION_FILTER_FIELDS` from (`sort_filter_fields`, `sort_filter_field_kinds`,
`sort_filter_relation_fields`, `sort_filter_enum_members`), so the panel offers exactly what the
list accepts:

- A `string` column is `text`; `enum`, `boolean`, `number` and `decimal` keep their kind; a `date`
  column (also `date-time` and `time`) is sort-only.
- Record id columns (`id`, `creator_id`, `assignee_id`) and foreign key columns are left out. A
  foreign key's relation display column (the ones `RELATION_FILTER_FIELDS` lists) is offered as a
  `text` column that sorts and filters by the related record's label, also when the label is a
  dotted path through relations (`test_plan.name`, Issue #1459) or a list of paths matched word by
  word against its parts (`[test_plan.name, captured_at]`, Issue #1464;
  `list-filter-sort-column-type-dispatch.md` §2).
- `creator` and `updater` are offered after them on every entity whose model has the audit
  relations: `text` columns that sort and filter by the user's name, as in the dashboard widget
  filters. The grid has no column for them, so only the panel sorts and filters by them.
  The Expo list panel does not offer them (it offers only relation columns its form fields include).
- Internal bridge foreign keys (`approvable_id`, `attachable_id`, `commentable_id`, ...) are left out too. They are
  detected by `get_internal_bridge_fk_prop_names()` (`helpers/schema_helpers.py`), not by name, and listed in the list context
  as `sort_filter_panel_excluded`. Only the panel drops them: the REST list keeps them in its sort / filter allow-list.
- `label` is `Fields.<camelCase key>` when the translation exists and the title-cased column name
  otherwise.
- An enum column also carries `optionLabels` when the list translates its members for display.
- `searchKeys` are the entity's trigram search columns ([list-panel-trigram-filter.md](list-panel-trigram-filter.md));
  an entity with none has no search box.

## Date range (dashboard widget editor)

A field of kind `date` that the spec lists in `filterKeys` gets a **From** / **To** pair of day inputs instead of a text
box. The pair is kept as one filter text, `<from>..<to>` with either side optional (`lib/_list_query_date_range.ts`, Web
only; the Expo copy of `lib/_list_query.ts` has no date filter). A picked day applies at once. The entity lists never
list a date field in `filterKeys`, so they are unchanged; the dashboard widget editor does, and turns the range into
`onOrAfter` / `before` conditions ([dashboard-guide.md](dashboard-guide.md) "Filters").

## Search columns and trigram indexes

Which columns the search box matches, the `x-trigram-filter` override and how the indexes are created are in
[list-panel-trigram-filter.md](list-panel-trigram-filter.md).

## How the Web lists use it

`ResponsiveListClient` passes `listQuery` to the layout it picks: `DataGridClient` above 768px,
`CardListClient` below. Both show the panel only when `listQuery` is set and the list is
server-paged (`fetchPage`); a list without it behaves as before.

- A change to the search, the sort or a filter queries again from the first page. Text typed into the
  search box or a filter box waits 300 ms (`LIST_QUERY_DEBOUNCE_MS`) for the typing to pause; a
  click (sort, choice, clear) applies at once.
- **Desktop grid.** The grid keeps its header sort and its own filter menu. The panel owns the sort:
  the grid shows the first panel sort column it has a column for, and a click on a column header
  replaces the whole sort with that one column. Filters from the panel and from the grid's menu apply
  together; on a field both filter, the grid's filter wins.
  The `sortModel` handed to the grid is derived from the panel state and **must be memoized**
  (`useMemo` in `DataGridClient`): MUI DataGrid calls `setSortModel` whenever the prop's identity
  changes, publishes `sortModelChange`, and its pagination hook answers that by navigating to page 0.
  A fresh array on every render therefore reset every next/previous page click back to the first
  page (app-generator#1381). Any other controlled grid model derived during render needs the same care.
- **Cards.** The cards have no header, so the panel is the only way to sort and filter them.

## Tests

- `lib/_list_query.test.ts` — the shared logic.
- `components/_standard/ListQueryPanel.test.tsx` — the panel: several sort columns and their order,
  several filtered fields, enum labels, clearing, debounced typing, the date range.
- `lib/_list_query_date_range.test.ts` — the range text and the day arithmetic.
- `components/_standard/ResponsiveListClient.listQuery.test.tsx` — the request each layout sends
  (desktop and phone-sized viewport), and a header click replacing the panel sort.
- `components/_standard/DataGridClient.test.tsx` (`Server-mode pagination (#1381)`) — next/previous
  page in server mode, with and without the panel, staying on the requested page.
- `code_generator/tests/test_trigram_filter.py` — the search columns (search target default,
  `true` / `false` overrides), the shared `_v2` indexes, validation and the `fields:` round trip.
- `code_generator/tests/test_list_query_panel.py` — the generated spec, the clients' wiring and the
  Expo copy.
- `cypress/e2e/list_query_panel.cy.ts` (desktop) and `cypress/e2e/mobile/list_query_panel.cy.ts`
  (375px viewport) — search, multi-field filter, multi-column sort and their combination against the
  `role` list, plus the header click on the grid. The existing generated filter/sort specs and
  `list_filter_sort_relation_column.cy.ts` run unchanged against the grid's own header controls.
