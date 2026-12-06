# Dashboard Guide

How to put an entity on the dashboard, how users build chart widgets, and how to call the aggregate endpoint.
The schema keys are reference material in [schema-yaml-configuration.md](schema-yaml-configuration.md)
("Dashboard membership"); this guide is the how-to.

A dashboard is a named page of **widgets**. Each widget is one chart that counts the records of one entity, or adds up
one of its numeric fields (Issue #1473), grouped by one field. The dashboard and its widgets are the built-in `dashboard` and `dashboard_widget` entities; the pages live
under `/dashboard`.

## For schema authors

### Opt an entity in

```yaml
resource:
  x-display:
    dashboard: true
```

Only entities with `x-display.dashboard: true` can be a widget's data source. The flag is independent of
`x-display.table` and `x-display.chart`. If no entity opts in, the widget editor shows a notice with a link to the schema
documentation and every existing widget reports that there is no data source.

### Which fields can be grouped or filtered

The generator writes a catalog of the fields of each opted-in entity to `lib/dashboard/catalog.ts`
(`build_dashboard_catalog` in `code_generator/generators.py`). The same list serves **Group by** and **Series field**
(what a widget may **filter** by is wider; see "Filters" below). A field is in the catalog when it is one of:

| Kind (shown in the editor) | Schema fields |
|---|---|
| reference | a `many-to-one` foreign key (values are labelled with the target's `labelField`: one column, a dotted path such as `test_plan.name` read through the relation, or a list of either (Issue #1464), composed as the list shows it; see "Reference labels" below) |
| choice | an integer or string field with an `enum` (native enums and legacy integer enums) |
| yes/no | a `boolean` |
| number | an `integer` or `number` without `enum` |
| date/time | a string with `format: date` or `format: date-time` |

**Reference labels** (Issue #1450, #1464). The catalog carries a reference's `labelField` as its parts
(`fk_label_parts`: one `{ path, kind }` per path, `LabelPart` in `lib/_label_parts.ts`; built by
`helpers/label_field.label_parts`). The aggregate reads the target rows with one nested `select` that merges the parts
through the same relation (`labelSelect`) and composes each label with `renderLabel`, the rules of the list's own FK
column: parts joined with one space (an empty part keeps its separator), date / date-time / time parts through
`formatLabelValue` in the server's time zone, an integer enum part by its (untranslated) label, a string enum part by its
stored value. A target whose parts are all empty is `(unnamed)`. There is no fallback to `name`: before Issue #1464 a
list `labelField` was read as `name`, a Prisma error when the target had no `name` column. If two targets compose the
same label, the widget is not drawn and reports the duplicate (`duplicateLabels`, Issue #1462).

The catalog always adds four fields to every opted-in entity, because the generated models carry them:
`creator_id` (Creator) and `updater_id` (Updater), both references to `user`, and `created_at` and `updated_at`
(date/time). `id` is never offered. An opted-in entity therefore always has at least these four fields, and is never
left out of the catalog for lack of a groupable field.

Free text strings (without `enum` or a date format), decimals and other column types are not in the catalog and cannot be
used as Group by or Series; they can be filtered. A decimal can be summed (see the next section).

### Which fields can be summed

A widget whose **Aggregate** is `sum` adds up the values of its **Value field** instead of counting records
(Issue #1473). The catalog lists, per entity, the fields a sum may add up in `value_fields` (`_dashboard_value_kind` in
`code_generator/generators.py`):

| Kind (shown in the editor) | Schema fields |
|---|---|
| number | an `integer` or `number` without `enum` |
| decimal | a Prisma `Decimal` column (`_prisma_decimal_type`) |

A foreign key, an enum (also an integer enum), text, a date, a boolean and a Json column are never value fields, and the
audit columns are not added. An entity without a numeric column has an empty list; its widgets can only count.

The sum is exact: a Decimal is added as a decimal, not as a binary floating-point number, so `10.10 + 20.20` is
`30.3`. Without a time bucket the database adds up (`groupBy` with `_sum`); with a time bucket the rows are read and
added in `lib/dashboard/value-sum.ts` (scaled BigInts from the value's decimal text). An empty value adds nothing,
and a group whose values are all empty is `0`. The result reaches the chart as a JavaScript number.

The field name that becomes a Prisma argument key (`_sum: { <field>: true }`, `select`) is the catalog entry's own
`name` (`resolveSummed` in `lib/dashboard/aggregate-core.ts`), not the request's `value_field` string, even though
`findWidgetProblems` has already matched the two. A computed key built from the request string is reported by CodeQL
as `js/remote-property-injection` (PR #1474); group-by and series keys avoid it the same way, through
`findDashboardField`.

### What the widget editor offers

`components/dashboard/widgets.tsx` replaces the generated child grid of `dashboard.widgets` (it is mounted with
`x-custom-component` on that array; see [code-generation-custom-extensions.md](code-generation-custom-extensions.md)).
Per widget it shows:

- **Name**
- **Data source**: a list of the opted-in entities the signed-in user may `read`, with their translated labels. The stored
  value is the entity key.
- **Chart type**: Pie, Column, Bar or Line.
- **Group by**: a list of the data source's catalog fields, each labelled with its kind. A line chart offers date/time
  fields only.
- **Aggregate**: Count (the default: each record adds 1) or Sum.
- **Value field**: offered only for Sum; the data source's value fields, each labelled with its kind (number or
  decimal).
- **Time bucket**: offered only when Group by is a date/time field (Day, Week, Month, Quarter, Year).
- **Time zone**: the zone in which date-time bucket boundaries fall. Default UTC.
- **Series field**: offered for every chart type except Pie; any catalog field other than Group by.
- **Stack mode**: offered for Bar and Column once a Series field is chosen (Grouped, Stacked, Normalized).
- **Filter**: the entity list's own filter panel for the data source (see "Filters" below).

The editor corrects a row when a change makes a setting inapplicable (`components/dashboard/widget-rules.ts`): changing
the data source clears Group by, Series, Time bucket, Stack mode and Value field, and drops the filter conditions the new
data source cannot filter by; setting Aggregate back to Count clears the Value field; a line chart gets a default time bucket; a Pie
chart drops its series and stack mode; a Series equal to Group by is cleared; a Bar or Column with a series and no
time bucket defaults to Grouped. A stored field the data source no longer offers stays visible and flagged until the user
changes it. Widgets can be reordered and removed.

### Problem messages

When a widget cannot be drawn, the page shows a message that names the setting, says why and says how to fix it
(namespace `DashboardWidgetProblem` in `messages/en.json` and `messages/ja.json`). One function,
`findWidgetProblems` in `lib/dashboard/widget-problem.ts`, produces them for the aggregate call, the dashboard save and
the editor.

| Code | Cause | Setting named |
|---|---|---|
| `noDataSources` | no entity has `x-display.dashboard: true` | none |
| `dataSourceUnavailable` | the entity is not (or no longer) opted in | Data source |
| `noPermission` | the viewer may not `read` the entity | Data source |
| `unknownField` | Group by or Series is not in the data source's catalog, or a filter condition names a field the data source cannot filter by (for example it was removed) | that field (Filter) |
| `bucketNeedsDatetime` | Time bucket on a field that is not date/time | Time bucket |
| `lineNeedsBucket` | line chart without a Time bucket | Time bucket |
| `stackNeedsSeries` | Stack mode without a Series field | Stack mode |
| `timezoneNeedsDatetime` | a non-UTC Time zone on a field that is not a date-time (a date-only field is not a date-time) | Time zone |
| `invalidFilterValue` | a filter condition's value does not fit its field | Filter |
| `invalidFilterOperator` | a filter condition's operator does not apply to its field | Filter |
| `malformedFilter` | `filter_conditions` is not a list of at most 20 conditions | Filter |
| `seriesSameAsGroup` | Series is the same field as Group by | Series field |
| `duplicateLabels` | two distinct values of Group by (or Series) have the same label in the data, e.g. two snapshots of one test plan labelled by `test_plan.name`; several ids that all read "(unknown)" or "(unnamed)" count too. Found by the aggregate only, never on save | Group by or Series field |
| `unknownAggregate` | `aggregate` is not `count` or `sum` (only the REST route can send another value); the params name the allowed ones | Aggregate |
| `valueFieldRequired` | Aggregate is Sum and no Value field is set | Value field |
| `unknownField` (Value field) | the Value field is not one of the data source's value fields (text, an enum, a foreign key, or a removed column) | Value field |
| `valueFieldNeedsSum` | a Value field is set while Aggregate is Count | Value field |
| `negativeValues` | a sum is negative and the chart is a Pie, or a Column / Bar with Stack mode Normalized: neither a slice nor a share can be negative. Found in the data where the chart is drawn (`findOutputProblems`), never on save or by the REST route, which returns the negative value | Chart type (Pie) or Stack mode |

`duplicateLabels` (Issue #1462) depends on the data, so code generation cannot reject it. `aggregateForWidgetCore`
compares the labels of the distinct raw values on every path (single, two-field, time-bucketed single and two-field), for
the categories and for the series, and throws the problem instead of returning a chart whose bars of different values
would be merged. The params name the field and up to three repeated labels. A null value is one value labelled
"(unspecified)" on every path (a nullable boolean's null is no longer a second "No"). Raw values are compared by value,
so equal timestamps (a new `Date` object per row) are one value; a Date is compared by its ISO string, milliseconds
included. A date-time group-by or series without a time bucket is labelled with `String(date)`, which has no
milliseconds: showing them would be more detail than a chart label needs. So two instants in the same second are two
values with one label, and the widget reports `duplicateLabels`; a time bucket groups them instead.

**Chart axes** (`components/_standard/DashboardChart.tsx`, Issues #1461 and #1462). A category axis gets the category
indices as data and shows the labels through `valueFormatter`: MUI X Charts' band scale merges equal values, so a chart
must never depend on labels being unique. The horizontal category axis (column X axis, line X axis) has
`height: 'auto'`: with MUI's default 25px a tick label has about 16px of height, and with a fallback font whose line is
taller MUI ellipsized every label to an empty string. When a label is longer than 8 characters the tick labels are
rotated by -45°, and on the tick a label is cut to 16 characters ending in "…"; the tooltip shows the whole label. The
horizontal bar chart's Y axis keeps the full label (the band height bounds it). No widget setting is involved.

`negativeValues` depends on the data and on the chart type, which the aggregate request does not carry, so the widget
card checks the result before drawing it (`components/_standard/DashboardWidget.tsx`). A Column, Bar or Line chart, or a
Grouped or Stacked bar, draws a negative value below the axis.

Two other widget states are not problems with a setting: a filter that matches no rows shows "No data matches this
chart.", and an unexpected failure shows "The chart could not be loaded. Reload the page; if it keeps failing, contact an
administrator."

Saving a dashboard runs the same rules (`lib/dashboard/service_validation_custom.ts`) and rejects a widget that cannot be
drawn with an error on the `widgets` field that names the widget by position and name. A widget that was saved earlier
and is left unchanged is not judged again, so a dashboard whose data source was removed can still be opened and edited.
`lib/dashboard/service_validation_custom.ts` is a tracked file in the generator, so it reaches an app with the
generator's submodule pointer. Only an app that supplies its own `prj/lib/dashboard/service_validation_custom.ts`, which
`scripts/prj_sync.py` copies over the generator's file, must contain
`validateWidgets(DASHBOARDABLE_ENTITIES, data.widgets, stored)` itself.

### Permissions and row scope

A widget counts only the records its viewer could list on the entity's own page, through both the page (Server Action)
and the REST endpoint:

- the viewer needs `read` on the data source;
- every query is limited by the entity's row-level read scope: organization isolation, `x-self-only` (with its audited
  `admin_bypass`), `x-filter-values`, and Creator/Assignee-only read;
- the labels of a reference field come from the **target** entity, through the target's read permission and scope; a label
  the viewer cannot read is shown as `(unknown)`. When the `labelField` runs through a relation (`test_plan.name`), the
  entities on the way are not checked again: the label reads as it does in the entity's lists and forms (Issue #1450). A
  relation on the way that is not set gives `(unnamed)`.
- a filter condition only narrows those rows: it cannot reach a record the viewer could not list.

An entity without a recorded scope entry in `lib/dashboard/access-scope.ts` is never readable through the dashboard.

## For end users

### Add a widget

1. Open the dashboard and choose to create or edit one.
2. Choose **Add widget**.
3. Enter a **Name** and pick the **Data source**: the kind of record you want to count.
4. Pick a **Chart type** and **Group by**: the field whose values become the bars, slices or points.
5. Keep **Aggregate** at Count to count records, or choose Sum and a **Value field** to add up an amount instead.
6. Optionally pick a **Series field**, **Time bucket**, **Time zone**, and open **Filter** to narrow the records.
7. Save. Any setting that cannot work is reported on the widget and rejects the save.

A Count widget shows how many records have each value; a Sum widget shows the total of the Value field for each value.

### Settings and valid combinations

| Setting | Meaning | Applies when |
|---|---|---|
| Data source | which records are counted | always; only entities you may read are listed |
| Chart type | Pie, Column, Bar or Line | always |
| Group by | the field whose values form the categories | always; a line chart needs a date/time field |
| Time bucket | groups date/time values into Day, Week (Monday start), Month, Quarter or Year | Group by is date/time; required for Line |
| Time zone | the zone in which a Day, Week, Month, Quarter or Year starts | Group by is a date-time field (a date-only field always keeps its stored calendar date) |
| Series field | splits each category into one series per value | Column, Bar and Line; not Pie |
| Stack mode | Grouped, Stacked or Normalized (shares of the total) | Column and Bar with a Series field |
| Filter | counts only the records that match every condition | optional |
| Aggregate | Count (each record adds 1) or Sum (each record adds its Value field) | always; default Count |
| Value field | the number or decimal field a Sum adds up | Aggregate is Sum (required then) |

Records with no value in the grouped field appear under `(unspecified)`. In a Sum, a record with no value in the Value
field adds nothing. A Pie chart, or a Normalized stack, cannot show a negative sum: the widget says so instead of drawing.

### Labels and language

Everything a widget shows goes through `messages/<locale>.json` (the `DashboardView` section for widget text), and
the chart labels match the entity list and forms:

- the card subtitle names the data source and the Group by field by their `EntityLabel` and `Fields` words;
- enum categories use the option labels of the field's enum section (the catalog field's `enum_namespace`: the
  Prisma enum name, or `x-enum-namespace` when set); a value without a translation is shown as stored;
- Yes / No, `(unspecified)`, `(unknown)` and `(unnamed)` use `DashboardView` keys;
- the CSV export uses the same translated labels and column headings;
- a Sum widget names its Value field: the card subtitle reads "Order: sum of Amount, grouped by Status"
  (`DashboardView.subtitleSum` / `subtitleSumWithZone`), and the single-series line legend and the CSV value column read
  "Sum of Amount" (`DashboardView.sumOf`) instead of "Count". The Aggregate options come from the
  `DashboardWidgetAggregate` section.

The server action keeps returning the fixed English tokens; `lib/dashboard/localize-output.ts` translates them in the browser.
Date buckets and the names of records are shown as they are.

A series is drawn for a Column or Bar only when a Stack mode is set or a Time bucket is used. The editor sets Grouped when
you choose a series on a Column or Bar that has neither.

### Examples

- **Orders per month, split by status**: data source Order, chart type Column, Group by Created At, Time bucket Month,
  Series field Status, Stack mode Stacked.
- **Items per category**: data source Item, chart type Pie, Group by Category.
- **Open tickets by priority**: data source Ticket, chart type Bar, Group by Priority, Filter Status = Open.
- **Sales per month**: data source Order, chart type Column, Group by Ordered At, Time bucket Month, Aggregate Sum,
  Value field Amount (a Decimal column).
- **Pre-aggregated counts**: data source Daily Stat (one row per day already holding a `visits` count), chart type
  Line, Group by Day, Time bucket Week, Aggregate Sum, Value field Visits.

(The entity and field names are placeholders; use the ones your app offers.)

### Filters

A widget's filter is a list of conditions, all of which a record must match (Issue #907). The editor shows the same
filter panel as the entity's list (`components/_standard/ListQueryPanel.tsx`), scoped to the data source, without the
search box and the sort:

- every column the entity list can filter is offered, free text included: text (contains, ignoring case), number,
  decimal, choice and yes/no, plus each reference by its record's label (contains);
- a date or date-time column gets a **From** / **To** day pair (the list panel offers no date filter). Both days count in
  full. Days are UTC calendar days, whatever the widget's time zone;
- a condition the panel cannot show (another operator set through the REST API, a migrated filter on a reference id, a
  second condition on one field) is listed beside the panel and can be removed.

A value that does not fit its field is reported on the widget ("not a valid Filter value") and the dashboard is not
saved.

**What is offered.** `dashboard_filter_spec()` (`code_generator/generators.py`) writes, per data source, the entity
list's own filter inputs into the catalog entry's `filter`: the allow-list and column kinds `getters.ts` hands to
`buildFilter` (`FILTERABLE_FIELDS`, `FIELD_KINDS`, `RELATION_FILTER_FIELDS`, `ENUM_MEMBERS`, `DECIMAL_SCALES`), and the
panel's fields. The relations are the list's relation display columns plus every `many-to-one` / `one-to-one` foreign key,
whatever its `labelField` (one column, a dotted path of to-one relations such as `test_plan.name` (Issue #1459), or a
list of either (Issue #1464); build_context's `relation_label_parts`), and the `creator` / `updater` relations (by
`user.name`). Each is the list's own `RELATION_FILTER_FIELDS` entry (`{ field }` or `{ parts }`), so a widget filter on
a reference matches exactly as the list filter does: a list labelField word by word against its parts
(`docs/knowledge/list-filter-sort-column-type-dispatch.md` §2). Record ids, foreign-key columns, internal bridge
columns and `format: time` columns are not offered in the panel (the REST API still accepts a condition on an id or
foreign-key column, as the list does).

**How it is stored and applied.** `dashboard_widget.filter_conditions` is a Prisma `Json` column (`@default("[]")`)
holding

```json
[
  { "field": "status", "value": "open" },
  { "field": "project", "value": "apollo" },
  { "field": "due_on", "operator": "onOrAfter", "value": "2026-01-01" },
  { "field": "due_on", "operator": "before", "value": "2026-02-01" }
]
```

Each condition is one entry of the entity list's filter (`FilterEntry` of `lib/_pagination.ts`) with its field name.
`lib/dashboard/filter-conditions.ts` checks it and turns it into a Prisma clause with the list's own `buildFilter`, so a
widget converts values exactly as the list does. Without `operator` the kind's default applies (what the panel sends).
The operators per kind:

| Kind | Operators |
|---|---|
| text | `contains` (default), `equals` (whole value, ignoring case), `startsWith`, `endsWith`, `isAnyOf` (a list of values) |
| choice | `is` (default), `equals`, `not`, `isAnyOf` |
| yes/no | `is` (default), `equals`; the value is `true` or `false` |
| number, decimal | `=` (default), `equals`, `!=`, `>`, `>=`, `<`, `<=`; the value is a plain number such as `12` or `-3.5` |
| date/time | `is` (default), `equals`, `not`, `after`, `onOrAfter`, `before`, `onOrBefore`; the value is a date JavaScript can read |
| reference (by label) | `contains` (default) |

Values may be JSON strings, numbers or booleans; they are read as text, the way list query parameters arrive. A widget
holds at most 20 conditions. Where the list drops a value it cannot use (an unparseable date, a choice the enum does
not have), the widget reports it instead (`invalidFilterValue`). The rules are the same at view time, on save and in the
editor (`findWidgetProblems`).

### Labels through a relation

A reference whose `labelField` runs through relations (`labelField: test_plan.name`, or
`test_plan_case.test_case_version.title`) can be the Group by or Series field. The aggregate selects the label as a
nested select (`{ test_plan: { select: { name: true } } }`) and reads it along the path (`buildLabelSelect` /
`readLabelPath` in `lib/dashboard/aggregate-core.ts`). Before Issue #1450 such a field failed with
`PrismaClientValidationError: Unknown field 'test_plan.name' for select statement`.

### Upgrading widgets with the former single filter

Before Issue #907 a widget had one filter, `filter_field` = `filter_value` (an exact match). Both columns are replaced by
`filter_conditions`. The generator ships no migrations: write the migration from
`prisma/sql/dashboard_widget_filter_conditions_migration.sql` (`prisma migrate dev --create-only`, then replace the
generated body, because Prisma's own diff drops the two columns before anything can copy them), and deploy it with
`prisma migrate deploy`. Each widget with a filter gets one condition `{ field, operator: "equals", value }`, which
matches as before (ignoring case for a text field); the others get an empty list. A migrated filter on a reference keeps
the referenced id: the editor lists it beside the panel, where it can be removed and replaced by a filter on the label.
A migrated filter on a field the data source can no longer filter by (for example `updater_id`, which the list does not
filter) is reported as `unknownField` until it is removed. `cypress/e2e/api/dashboard_widget_filter_migration.cy.ts`
runs the template against PostgreSQL.

### Upgrading: the aggregate and value field columns

Issue #1473 adds two columns to `dashboard_widget`: `aggregate` (native enum `DashboardWidgetAggregate`, `count` or
`sum`, default `count`) and `value_field` (`String?`). Both have a default, so `prisma migrate dev` writes the migration
on its own and every existing widget keeps counting. A REST client that saves widgets without these fields stores
`count`.

### Export

A widget that shows data has an export button that downloads the displayed counts (or sums) as a UTF-8 CSV file (with a byte-order
mark, which Excel reads). Only CSV is produced.

### When a chart is not shown

Read the message on the widget; the table under "Problem messages" lists each one. Typical fixes: choose another data
source or field that still exists, set a Time bucket for a line chart, set a Series field or clear Stack mode, clear a
Time bucket on a field that is not a date, or ask an administrator for read access to the data source.

## For integrators: `POST /api/dashboard/aggregate`

The route exists when at least one entity opts in. It is generated to `app/api/dashboard/aggregate/route.ts`.

**Authentication.** `authenticate()` from `lib/api-auth.ts`: an API key, or a mobile access token in
`Authorization: Bearer ...`. The caller needs `read` permission on `entity_name`, and the entity's row-level read scope is
applied as described above.

**Request body (JSON).**

| Field | Required | Meaning |
|---|---|---|
| `entity_name` | yes | an opted-in entity |
| `group_by_field` | yes | a catalog field of that entity |
| `series_field` | no | a second catalog field; yields a multi-series result |
| `group_by_bucket` | no | `day`, `week`, `month`, `quarter` or `year`; omit or `null` for no bucketing. Any other value, including integers, returns 400 naming the allowed values |
| `timezone` | no | a `Timezone` enum literal such as `asia_tokyo`; default `utc`. An unknown value returns 400, as does a non-UTC zone on a field that is not a date-time |
| `filter_conditions` | no | a list of conditions, as stored on a widget (see "Filters"), combined with AND |
| `aggregate` | no | `count` (default: each record adds 1) or `sum`. Any other value returns 400 `unknownAggregate` naming the allowed values |
| `value_field` | with `sum` | a value field of the data source (see "Which fields can be summed"). Missing with `sum`, not a value field, or sent with `count`, it returns 400 (`valueFieldRequired`, `unknownField`, `valueFieldNeedsSum`) |

The former `filter` (`{ "field", "value" }`) and `conditions` (`[{ "field", "operator", "values" }]`) fields were replaced
by `filter_conditions`; a request that still sends either is refused with 400 naming `filter_conditions`.

**Response (200).** One of

```json
{ "kind": "single", "data": [{ "label": "open", "count": 12 }], "timezone": "asia_tokyo" }
{ "kind": "multi", "categories": ["2026-01", "2026-02"], "series": [{ "label": "open", "data": [3, 5] }], "timezone": "asia_tokyo" }
```

`timezone` is present only when the buckets were computed in a zone other than UTC. For a sum, `value_field` names the
summed field and each `count` (and each number in a series' `data`) is the sum of that field, not a number of records;
the key keeps its name so the response did not change shape. A negative sum is returned as it is. Bucket labels are `YYYY-MM-DD`
(day, and the Monday of a week), `YYYY-MM`, `YYYY Qn` and `YYYY`.

**Errors.** A request the data source cannot answer returns HTTP 400 with `{ "error", "code", "setting", "params" }`,
where `code` is one of the codes in "Problem messages" and `error` is an English sentence. A missing `entity_name` or
`group_by_field` returns 400 `entity_name and group_by_field are required`. Missing `read` permission returns 403.

**Limits.** The route has no row cap and no paging. A bucketed request reads the grouping field (and series field) of
every record the caller may read and groups them in the application; an unbucketed request groups in the database.

## Tests

- `lib/dashboard/widget-problem.test.ts`, `lib/dashboard/widgets-validation.test.ts`,
  `lib/dashboard/aggregate-core-problem.test.ts`: the filter rules (each kind, operators, malformed lists) at view time and
  on save.
- `lib/dashboard/aggregate.test.ts`: the Prisma clause of each condition kind, AND, and labels through one and two
  relations (group-by, series, bucketed series, a relation that is not set); a sum on each of the four paths, and the
  refusal of a sum that does not fit before any query.
- `lib/dashboard/value-sum.test.ts`: exact decimal sums, signs, empty values, exponent notation.
- `lib/dashboard/widget-problem.test.ts` (aggregate, value field, `findOutputProblems`),
  `components/dashboard/widget-rules.test.ts`, `components/_standard/DashboardWidget.test.tsx`: the Sum rules in the
  editor and on the card, including the negative-value refusal.
- `components/dashboard/filter-panel.test.ts`, `components/dashboard/widgets.test.tsx`,
  `components/_standard/ListQueryPanel.test.tsx`: the panel in the editor, the From / To day range, conditions the panel
  cannot show.
- `code_generator/tests/test_dashboard_catalog.py`, `test_dashboard_e2e_fixture_compose.py`, `test_json_column.py`,
  `test_schema_deriver.py`: the generated filter spec, the dotted `labelField`, the Json column.
- `npm run test:dashboard-e2e-gate` (update-generator gate step 14h): builds an app from the default schema plus
  `code_generator/tests/fixtures/dashboard_e2e_gate/` (`dg_ticket`, with a column of every filter kind and
  `milestone_id` labelled `project.name`) and runs its API and UI specs: every condition kind through
  `POST /api/dashboard/aggregate`, refusals, permission and organization scope, saving conditions, the editor's panel in the
  browser, and labels through a relation; `dashboard_sum_api.cy.ts` / `dashboard_sum_ui.cy.ts` (Issue #1473) sum
  `amount` (Decimal) and `points` (Int) on every path, refuse an aggregate or value field that does not fit (aggregate and
  save), keep to the caller's permission and organization, build a Sum widget in the editor and refuse a negative pie.
