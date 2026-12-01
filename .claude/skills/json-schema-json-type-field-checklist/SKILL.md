---
name: json-schema-json-type-field-checklist
description: |
  When adding a field whose Prisma type is `Json` (a JSON blob column, e.g. a
  notification payload or dashboard_widget.filter_conditions), decide whether
  to declare it in `json_schema.yaml`'s `properties:` and what the generator
  does with it. Since Issue #907 `code_generator/schema_deriver.py` derives
  `Json` (`type: object` plus the internal `_prisma_json_type` marker, its
  `@default("...")` text parsed to a value); before that it raised
  `SchemaDivergenceError` ("unsupported Prisma scalar type 'Json'"). Declare
  the field only when generated code must read or write it (for example a
  column of an embedded child that the parent's service writes); a column only
  hand-written code touches can stay Prisma-only. Trigger when designing a new
  entity/field backed by a Prisma `Json` column, when `generate-code` fails with
  `SchemaDivergenceError` naming a Json field (an old generator, or a
  `@default` that is not JSON), when Prisma refuses `null` for a Json column on
  write, or when reviewing a design doc's YAML snippet that declares a
  Json-typed field under `properties:`.
  Do NOT use for: SchemaDivergenceError raised for reasons other than the
  field's Prisma type (e.g. a field-level fact mismatch between
  json_schema.yaml and schema.prisma — see `build_user_schema.py`'s R5 check).
  Adding String/Boolean/Int/DateTime/Decimal fields.
---

# json-schema-json-type-field-checklist

## North Star

`code_generator/schema_deriver.py` maps a Prisma `Json` column to JSON-schema
`type: object` and sets `_prisma_json_type: true` on the property
(`_SCALAR_JSON_TYPE` and `derive_property()`). The `type` is nominal: the
value may be any JSON, an array included. Downstream codegen reads the marker:

| Where | What a Json column gets |
|---|---|
| TypeScript types, service parameters | `any` |
| New row of an embedded child grid (`form_upsert_context`) | its `@default` as a JSON literal (`[]`); `null` only when nullable without a default |
| Embedded child grid column (`column_def_context`) | read-only, shown as `JSON.stringify(value)` |
| OpenAPI (`generators_openapi._clean_field_schema`) | no `type`, `description: Any JSON value.` unless one is given |
| Generated Cypress test values | skipped (`type: object`) |

No input is generated. A field users edit needs an `x-custom-component`
(`components/dashboard/widgets.tsx` edits `dashboard_widget.filter_conditions`).

## Checklist

1. **Declare it only if generated code must carry it.** A column of an
   embedded child is written by the parent's generated service only when it is
   declared (`dashboard_widget.filter_conditions`). A column only hand-written
   code reads or writes (`notification.payload`, written by `lib/_notifier.ts`)
   can stay Prisma-only, like `approvable.rejection_reason`.
2. **Give a non-null column a default** (`Json @default("[]")`). Prisma's
   client refuses a plain `null` for a Json column (it wants `Prisma.DbNull` /
   `Prisma.JsonNull`), so a nullable Json column written through a generated
   service fails on `null`. The default is a string literal holding JSON
   text; quotes inside are escaped (`@default("{\"a\": 1}")`). A default that
   is not JSON fails derivation with `SchemaDivergenceError`.
3. **Validate the shape yourself.** Nothing generated checks what the JSON
   holds. Reject a bad value in the entity's (or parent's)
   `service_validation_custom.ts` before the write; check `null` explicitly
   when the column is not nullable (see `lib/dashboard/widgets-validation.ts`,
   which also checks it when no rule would otherwise run).
4. **Compare by content.** Code that decides whether a stored row changed
   compares a Json value with `JSON.stringify`, not `===`.

## Do NOT

- Do not edit a Json column in a generated grid cell or text input: the cell
  editor would write a string into it. The generator keeps the column
  read-only for this reason.
- Do not rely on the nominal `type: object` to describe the value (it may be
  an array); describe it in the property's `description` if API readers need
  to know.
