# List Page Filter/Sort: Column-Type Dispatch

## What this covers

The generated list page's server-side filter/sort (`get{Parent}Page()` in
`getters.ts.jinja2`, backed by `buildFilter`/`buildOrderBy` in
`lib/_pagination.ts`) picks the correct Prisma `where`/`orderBy` clause
shape per column, based on that column's real type — not a single
hardcoded string `contains`. It also supports filtering/sorting by an FK
display column's relation labelField, not just the FK id column itself.

## The two capabilities

### 1. Per-column clause-shape kind

Every scalar column in `FILTERABLE_FIELDS`/`SORTABLE_FIELDS` also has an
entry in a generated `FIELD_KINDS` map (`getters.ts.jinja2`), one of:

- `'string'` — the default. A `contains`/`equals`/`startsWith`/`endsWith`/
  `isAnyOf` clause depending on the operator the user picked (unrecognized
  operator falls back to `contains`).
- `'enum'` — validated against the column's known raw-literal member list
  (`ENUM_MEMBERS`, generate-time) before building `equals`/`not`/`in`; an
  invalid value (including the column's own translated display label, not
  just a bare typo) drops the clause instead of reaching Prisma.
- `'boolean'` — coerced to a real boolean (`v === true || v === 'true'`)
  before an `equals` clause.
- `'decimal'` — exact/comparison match. Never coerced through `Number()`
  when the incoming value is already a string (precision loss risk on
  money-scale values); when it arrived as a JS number (the `type: 'number'`
  filter's native `<input type="number">`), re-quantized via `toFixed()`
  against a generate-time `DECIMAL_SCALES` map first — a browser number
  input round-trips a typed value through an imprecise IEEE-754 double
  before this function ever sees it.
- `'number'` — parsed with `Number(value)`; the clause is dropped
  (not applied) if the result is `NaN`, rather than sending a bad value to
  Prisma.
- `'date'` — parsed with `new Date(value)`; the clause is dropped if the
  result is an Invalid Date. Covers both `format: date-time` and
  `format: date` (date-only, `@db.Date`) columns.

Every kind above except `'string'`'s fallback also honors the specific
comparison operator the user picked in the UI (`not`/`after`/`>`/`isAnyOf`/
etc) — see `docs/knowledge/list-filter-sort-typed-columns.md` for the full
per-kind operator table and the client-side `GridColDef.type`/
`valueOptions` wiring that gives each kind its real filter control (a
value dropdown, a date picker, a checkbox) instead of a plain text box.

`FIELD_KINDS` is derived once per entity, at generate time, in
`build_context.py`'s `_column_filter_kind()`: it reads the same
`_prisma_native_enum_type` / `_prisma_decimal_type` / `format: date-time`
/ `format: date` markers `schema_deriver.py` already attaches to a
property definition — no new schema authoring is required for this to
work on an existing column.

Dropping an unparseable/invalid filter value is deliberate fail-closed
behavior: the request does not crash, but it also does not silently apply
a wrong filter — the column's clause is simply absent from that request's
`AND` list, so the other clauses (if any) still apply.

### 2. Relation display column filter/sort (via labelField)

An FK display column shown in `x-display.table` — e.g. `policy` on
`service_request`, backed by `policy_id` — filters and sorts through the
relation's label (its `x-relationship.labelField`), not the FK id. This is
driven by a generated `RELATION_FILTER_FIELDS` map (`getters.ts.jinja2`),
one `RelationFilter` (`lib/_pagination.ts`) per relation:

```ts
const RELATION_FILTER_FIELDS: RelationFilterMap = {
  'requestor_role': { field: 'name' },
  'progress_snapshot': { field: 'test_plan.name' },
  'capture': { parts: [{"path": "test_plan.name", "kind": "string"}, {"path": "captured_at", "kind": "date-time"}] },
  'creator': { field: 'name' },
  'updater': { field: 'name' },
};
```

- **`{ field }`**: a label of **one text column**, a column of the related
  row (`name`) or a dotted path through to-one relations to one
  (`test_plan.name`, Issue #1459). The filter value is one case-insensitive
  `contains` on that column, the whole value as typed.
- **`{ parts }`** (Issue #1464): **any other label**: a list labelField
  (`[test_plan.name, captured_at]`, dotted paths allowed inside it), or one
  column that is not text (`rank`, `test_plan.starts_on`). Each part is a
  path plus the kind of its column (`LabelPart` in `lib/_label_parts.ts`).

`buildFilter` / `buildOrderBy` nest each path one object level per segment
(`nestPath()` in `lib/_label_parts.ts`):

| entry | filter clause | orderBy |
|---|---|---|
| `{ field: 'name' }` | `{ requestor_role: { name: { contains: v, mode: 'insensitive' } } }` | `[{ requestor_role: { name: dir } }]` |
| `{ field: 'test_plan.name' }` | `{ progress_snapshot: { test_plan: { name: { contains: v, mode: 'insensitive' } } } }` | `[{ progress_snapshot: { test_plan: { name: dir } } }]` |
| `{ parts: [test_plan.name, captured_at] }` | `{ capture: { AND: [ { OR: [ { test_plan: { name: … } }, { captured_at: … } ] }, … ] } }` (below) | `[{ capture: { test_plan: { name: dir } } }, { capture: { captured_at: dir } }]` |

A to-one relation takes this shape in both `where` and `orderBy`, required
or optional (Prisma reads the plain object as the relation's `is` filter).
A row whose relation (at any hop) is not set never matches a relation
filter, and sorts as a null label (PostgreSQL puts nulls last in ascending
order, first in descending). A relation field's membership in `relations`
does not depend on `allowed`/`FILTERABLE_FIELDS` — relation columns were
never eligible for that flat allow-list, so they get their own gate. The
MUI filter operator is ignored for a relation column.

#### Matching a label of parts (Issue #1464)

The label is built in TypeScript (parts joined with one space), and the
project builds no SQL string (`raw-sql-policy.md`), so the filter matches
the label **as shown** approximately, by tokens (`labelFilterWhere()` in
`lib/_label_parts.ts`):

- **Tokens.** With one part, the whole value is one token. With several,
  the value splits at whitespace; a date followed by a time
  (`2026-11-27 10:30`) stays one token. At most **5 tokens**
  (`MAX_LABEL_TOKENS`); the rest of the text is ignored.
- **AND over tokens, OR over parts.** Every token must match at least one
  part. All tokens sit under **one** relation filter object, so the relation
  is joined once, and the parts of one hop sit side by side in the `OR`.
- **A token that no part can match** (a word against a label of only number
  and date parts) gives a clause no row matches (`{ id: { in: [] } }`), not
  a dropped clause: the label does not contain it. A token a *typed* part
  cannot read just adds no alternative for that part (the fail-open rule of
  the scalar kinds, per part).
- **The separator** is never a match target on its own, and a token that
  spans it (`Regression 2026`) is two tokens that may match different parts.

How a token matches each part kind (`labelPartLeaf()`), and how the part
reads in the label (`renderLabel()`, the same rules as
`build_label_expression` in `code_generator/helpers/label_field.py`):

| kind | label shows | token matches | sort |
|---|---|---|---|
| `string` | the value | `contains`, case-insensitive | value |
| `enum` (string members) | the stored member, untranslated | the members whose text contains the token (case-insensitive) → `in` | stored value |
| `integer` with labels (an integer `enum: [free, pro]`) | `labels[value]`, untranslated | the values whose label contains the token → `in` | stored value |
| `integer` | `String(v)` | a whole number → `equals` (no partial digits: `1` does not match `12`) | numeric |
| `number` | `String(v)` | a plain number `-1.5` → `equals` | numeric |
| `decimal` | `String(v)` | a plain number → `equals` (as a string, exact) | numeric |
| `boolean` | `true` / `false` | `true` / `false`, case-insensitive | value |
| `date` | `YYYY-MM-DD` | `YYYY-MM-DD` / `YYYY-MM` / `YYYY` → that UTC day / month / year | time |
| `date-time` | `YYYY-MM-DD HH:mm` | as for `date` plus `YYYY-MM-DD HH:mm` (or `T`) → that minute, all in the **process time zone** | time |
| `time` | `HH:mm` | `HH:mm` → that minute of the day, process time zone | value |
| (null part) | `''`, its separator stays | never matches | nulls last ascending |

A label whose parts are all empty is shown as `(unnamed)` on the dashboard.

**Time zone.** A date-time or time part is drawn with `formatLabelValue`
(dayjs, the zone of the process that runs it). The list page formats FK
labels on the server (`page_list.tsx`'s formatting entries), as the
dashboard and CSV export do, so all three read one zone: the server's
(UTC on Vercel). The filter reads a date-time token as a range in that same
zone, so a value typed from a label finds its row. A per-user zone is not
supported here (decided for Issue #1464; it would be a change of every
label, not of the filter).

**Enum parts are not translated** in a label, in the list or on the
dashboard; a token matches the text the label shows (decided for Issue #1464).

**Sort.** By each part in labelField order, each by its **stored value**: a
date in time order, a number numerically (`Apollo 3` before `Apollo 12`), an
enum by its stored value, not by its translated label. This can differ from
the alphabetical order of the label text; that is intended.

**Cost.** A text part is an `ILIKE '%…%'` per token, which no B-tree index
serves; a list label is up to tokens × parts predicates under one join.
Typed parts are equality / range predicates an index can serve. No index is
required on the part columns (decided for Issue #1464, as for the end of a
dotted path in Issue #1459; the Issue #900 rule counts only an undotted
single-column labelField); the list query's statement timeout bounds the
scan. A pg_trgm index for label columns would be a separate change.

**Which relations** (`build_context.py`, `relation_label_parts` and
`sort_filter_relation_fields`, a list of `(relation, parts)`):

- a many-to-one / one-to-one (selector) relation column shown in
  `x-display.table`, whatever its labelField: one column (`entity_name`), a
  dotted path of to-one relations (`test_plan.name`,
  `test_plan_case.test_case_version.title`; Issue #1459), or a list of
  either (Issue #1464).
- `creator` and `updater`, by `user.name`, on every entity whose Prisma
  model has those relations to `user` (prisma-schema-conventions.md),
  as the dashboard widget filters already offered them. The list draws no
  column for them; the list panel (`listQuery`) offers them after the
  table's relation columns.

`_relation_label_parts()` checks every path of the labelField against
`prisma/schema.prisma` for every FK of the entity (shown in the table or
not, since the dashboard offers all of them), and
`helpers/label_field.label_parts()` gives each part its kind from the JSON
schema: every segment but the last must be a to-one relation field of the
model reached so far, and the last a column of the final model that is not
`Json` or `Bytes` (an object or array in the JSON schema). A missing
segment, a to-many hop, a relation as the last segment or a Json / Bytes
part fails `generate-code` with a message naming the entity, the property
and the segment. A one-column path to a column the Prisma model does not
have (a virtual label), or a path the JSON schema cannot resolve (which
`validate.py` reports as an error in a real run), leaves the relation
unfilterable, with a warning.
Before Issue #1464 a label column that was not `String` left the relation
unfilterable; it is now filtered by its kind.

`build_context.py` computes `relation_filter_fields_quoted` itself, from
`x-display.table` membership and the parent's own relation list — this is
*not* computed in
`generators.py`'s `page_list_context()` (which also derives relation
display formatting), because `generate.py` snapshots the render context
`getters.ts.jinja2` uses before `page_list_context()` ever runs for a
given entity; a value added there would never reach `getters.ts`.

## Which columns a list may search (Issue #901)

`FILTERABLE_FIELDS` / `SORTABLE_FIELDS` used to hold every scalar column of
the entity, so `GET /api/{entity}?f.<column>=` could filter, and `sort=`
order, by a column with no index and no UI control. Both now hold only the
columns the database can search through an index, decided at generate time by
`_searchable_columns()` (`code_generator/build_context.py`):

1. **Enum and boolean columns** stay searchable with or without an index (the
   Issue #726 exemption, unchanged). The statement timeout below bounds a scan
   on one.
2. **Relation label columns** another entity reads through are indexed by the
   Issue #900 rule (`docs/knowledge/prisma-schema-conventions.md`, "Relation
   label indexing"); generation fails without the index, so rule 3 covers them.
3. **Every other column** only when `prisma/schema.prisma` gives it an index
   of its own: `@id`, a field-level `@unique`, or the leftmost column of an
   `@@unique([...])` or a B-tree `@@index([...])`. A trailing column of a
   composite index does not count, and neither does a `type: Gin` / `Gist` /
   `Hash` / `Brin` index. `created_at` and `updated_at` follow this rule too.

The index facts come from the parsed Prisma schema
(`PrismaModel.indexed_columns()` in `code_generator/schema_deriver.py`,
registered with `set_prisma_models()`). No schema key is involved: to make a
column searchable, write `@@index([column])`.

The narrowed set is the one source for everything that sorts or filters a
list: the REST route and the Server Action (`buildFilter` / `buildOrderBy`
drop any other field), the Web list panel (`listQuery`), the mobile list panel,
the dashboard widget filter (`dashboard_filter_spec`) and the OpenAPI
`sort` / `f.<field>` parameters. Relation display columns
(`RELATION_FILTER_FIELDS`) and the trigram search box are unaffected.

`generate-code` prints, after the entity loop, every entity's columns that are
not searchable for want of an index (`List search: ...`), so a review can see
what a schema change removes from search. For this repository's default schema
the list is `created_at` and `updated_at` on `user`, `setting`, `role`,
`organization`, `permission`, `approval_flow`, `dashboard` and `app_setting`,
plus `app_setting.scheduled_task_stuck_after_minutes` and
`app_setting.scheduled_task_recheck_minutes`. Consumer apps lose search on the
same kind of column; the list is in their own `generate-code` output.

#### Fixtures that cover every kind

A fixture entity that exists to exercise every filter kind must give each such column an index, or the column
drops out of `FIELD_KINDS` without any compile error, and the gate quietly stops covering that kind. This
happened to `filter_sort_gate_item` (step 14): after Issue #901 its number, decimal and date columns were gone
while `tsc` stayed green. Each such fixture therefore asserts its coverage:

| Fixture | Entity | Asserted by |
|---|---|---|
| `filter_sort_gate` | `filter_sort_gate_item` | `scripts/check_filter_sort_gate_fixture.sh` (every column's kind in `FIELD_KINDS`, `DECIMAL_SCALES`) |
| `dashboard_e2e_gate` | `dg_ticket` | `code_generator/tests/test_dashboard_e2e_fixture_compose.py` (the filter spec, with schema.prisma registered as generate.py does) |
| `mobile_entity_gate` | `mobile_note` | `code_generator/tests/test_list_query_panel.py` (the panel's sort / filter keys) |

A test that calls `build_context()` directly must register the parsed schema.prisma
(`set_prisma_models(parse_prisma_schema(...))`) to see this rule: without it nothing is narrowed.

## The statement timeout (query-side safeguard)

An enum or boolean column with no index is still searchable (rule 1), so a
filter on a rare value or a sort by it can scan the whole table. For such a
request the generated `get{Entity}Page()` runs its two queries (rows and
count) one after the other in a transaction whose `statement_timeout` is
`UNINDEXED_SEARCH_TIMEOUT_MS` (5 s), set with `set_config(..., true)` so it
ends with the transaction (`lib/_list_query_timeout.ts`). A cancelled query
answers `400` ("The search took too long ..."), an `ApiError`. The entity's
unindexed enum / boolean columns are `UNINDEXED_SEARCH_FIELDS` in its
`getters_internal.ts`; an entity with none (or a request that touches none)
keeps the two independent queries described in
`docs/knowledge/performance-improvements.md`, outside any transaction. A filter
with an empty value does not count as touching the column, matching
`buildFilter`, which drops it.

No row cap beyond `MAX_PAGE_SIZE` and no "first filter required" rule were
added: the timeout is what bounds the exempt columns, and a required filter
would break the unfiltered list every screen opens with.
