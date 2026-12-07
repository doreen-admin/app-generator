"""Tests for x-display list primary field validation (Section 6 of validate_schema).

A list-view entity must declare an x-display.table column with primary: true.
"""
import pytest
from validate import validate_schema, SchemaValidationError


def _make_schema(extra_defs: dict) -> dict:
    """Wrap extra definitions in a minimal valid schema with a _detail sentinel."""
    return {'definitions': extra_defs}


def _entity_schema(model: str, props: dict, required: list, xdisplay: dict,
                   extra_defs: dict | None = None) -> dict:
    """Build a schema containing one entity with x-generate on its view."""
    defs: dict = {
        f'__{model}': {
            'type': 'object',
            'required': required,
            'properties': props,
            'x-display': xdisplay,
        },
        model: {
            'x-generate': {'list': True},
            'allOf': [{'$ref': f'#/definitions/__{model}'}],
        },
    }
    if extra_defs:
        defs.update(extra_defs)
    return {'definitions': defs}


# ---------------------------------------------------------------------------
# (a) positive: required scalar primary field — generation passes
# ---------------------------------------------------------------------------

class TestRequiredPrimaryFieldPasses:
    def test_required_scalar_primary_passes(self):
        schema = _entity_schema(
            model='product',
            props={
                'id': {'type': 'string'},
                'name': {'type': 'string'},
            },
            required=['id', 'name'],
            xdisplay={'table': [{'name': {'primary': True}}]},
        )
        validate_schema(schema)  # must not raise

    def test_defaulted_non_nullable_scalar_primary_passes(self):
        """A column with a default is non-nullable although it is not listed as required."""
        schema = _entity_schema(
            model='product',
            props={
                'id': {'type': 'string'},
                'name': {'type': 'string', 'default': 'x'},
            },
            required=['id'],
            xdisplay={'table': [{'name': {'primary': True}}]},
        )
        validate_schema(schema)  # must not raise

    def test_defaulted_nullable_scalar_primary_rejected(self):
        schema = _entity_schema(
            model='product',
            props={
                'id': {'type': 'string'},
                'name': {'type': ['string', 'null'], 'default': 'x'},
            },
            required=['id'],
            xdisplay={'table': [{'name': {'primary': True}}]},
        )
        with pytest.raises(SchemaValidationError, match="list primary field 'name'"):
            validate_schema(schema)

    def test_required_fk_primary_with_required_label_passes(self):
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': 'name',
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
            },
        )
        validate_schema(schema)  # must not raise

    def test_list_labelfield_all_required_passes(self):
        """Multiple labelField paths where all final fields are required."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': ['name', 'code'],
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name', 'code'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                        'code': {'type': 'string'},
                    },
                },
            },
        )
        validate_schema(schema)  # must not raise


# ---------------------------------------------------------------------------
# (b) negative: optional primary field → rejected
# ---------------------------------------------------------------------------

class TestOptionalPrimaryFieldRejected:
    def test_nullable_scalar_primary_rejected(self):
        """Scalar primary field with nullable type raises SchemaValidationError."""
        schema = _entity_schema(
            model='product',
            props={
                'id': {'type': 'string'},
                'name': {'type': ['string', 'null']},
            },
            required=['id', 'name'],
            xdisplay={'table': [{'name': {'primary': True}}]},
        )
        with pytest.raises(SchemaValidationError, match="list primary field 'name'"):
            validate_schema(schema)

    def test_non_required_scalar_primary_rejected(self):
        """Scalar primary field absent from required list raises SchemaValidationError."""
        schema = _entity_schema(
            model='product',
            props={
                'id': {'type': 'string'},
                'name': {'type': 'string'},
            },
            required=['id'],  # 'name' not in required
            xdisplay={'table': [{'name': {'primary': True}}]},
        )
        with pytest.raises(SchemaValidationError, match="list primary field 'name'"):
            validate_schema(schema)

    def test_optional_fk_primary_rejected(self):
        """FK primary field where the FK prop is optional (nullable) raises."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': ['string', 'null'],   # nullable FK
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': 'name',
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="list primary field 'customer'"):
            validate_schema(schema)

    def test_non_required_fk_primary_rejected(self):
        """FK primary field where the FK prop is not in required list raises."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': 'name',
                    },
                },
            },
            required=['id'],  # customer_id NOT required
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="list primary field 'customer'"):
            validate_schema(schema)


# ---------------------------------------------------------------------------
# (c) negative: labelField reference is optional → rejected
# ---------------------------------------------------------------------------

class TestLabelFieldTargetOptionalRejected:
    def test_nullable_labelfield_target_rejected(self):
        """labelField final field is nullable on the target entity — raises."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': 'name',
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': ['string', 'null']},  # nullable
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="labelField path 'name'"):
            validate_schema(schema)

    def test_non_required_labelfield_target_rejected(self):
        """labelField final field not in required list on the target entity — raises."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': 'name',
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id'],  # 'name' not in required
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="labelField path 'name'"):
            validate_schema(schema)

    def test_dotted_labelfield_target_optional_rejected(self):
        """labelField dotted path where final field is optional on the walked entity."""
        schema = _entity_schema(
            model='lifestyle',
            props={
                'id': {'type': 'string'},
                'checkup_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'checkup',
                        'labelField': 'patient_rel.name',
                    },
                },
            },
            required=['id', 'checkup_id'],
            xdisplay={'table': [{'checkup': {'primary': True}}]},
            extra_defs={
                'checkup': {
                    'type': 'object',
                    'required': ['id'],
                    'properties': {
                        'id': {'type': 'string'},
                        'patient_rel_id': {
                            'type': 'string',
                            'x-relationship': {
                                'type': 'many-to-one',
                                'target': 'patient_rel',
                            },
                        },
                    },
                },
                'patient_rel': {
                    'type': 'object',
                    'required': ['id'],  # 'name' NOT required
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="labelField path 'patient_rel.name'"):
            validate_schema(schema)


# ---------------------------------------------------------------------------
# (d) multiple labelField — all paths validated
# ---------------------------------------------------------------------------

class TestMultipleLabelFieldHandling:
    def test_multiple_labelfield_all_required_passes(self):
        """List-form labelField where all paths resolve to required fields — no error."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': ['name', 'code'],
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name', 'code'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                        'code': {'type': 'string'},
                    },
                },
            },
        )
        validate_schema(schema)  # must not raise

    def test_multiple_labelfield_second_optional_rejected(self):
        """List-form labelField where the second path's field is optional — raises."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': ['name', 'code'],
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name'],  # 'code' NOT required
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                        'code': {'type': 'string'},
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="labelField path 'code'"):
            validate_schema(schema)

    def test_multiple_labelfield_first_optional_rejected(self):
        """List-form labelField where the first path's field is optional — raises."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': ['name', 'code'],
                    },
                },
            },
            required=['id', 'customer_id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'code'],  # 'name' NOT required
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                        'code': {'type': 'string'},
                    },
                },
            },
        )
        with pytest.raises(SchemaValidationError, match="labelField path 'name'"):
            validate_schema(schema)


# ---------------------------------------------------------------------------
# (e) non-primary column with table-level labelField — FK optionality detected
# ---------------------------------------------------------------------------

class TestNonPrimaryLabelFieldColumnValidation:
    def test_non_primary_optional_fk_with_label_field_passes(self):
        """Non-primary table column with labelField and optional FK — must NOT raise.

        Mirrors room_reservation.room: the column has labelField in x-display.table
        config but the FK (room_id) is nullable. Only primary fields are validated;
        non-primary columns with optional FK are allowed.
        """
        schema = _entity_schema(
            model='room_reservation',
            props={
                'id': {'type': 'string'},
                'room_type_id': {
                    'type': 'string',
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'room_type',
                        'labelField': 'name',
                    },
                },
                'room_id': {
                    'type': ['string', 'null'],  # nullable — non-primary, allowed
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'room',
                        'labelField': 'room_no',
                    },
                },
            },
            required=['id', 'room_type_id'],  # room_id intentionally absent
            xdisplay={
                'table': [
                    {'room_type': {'primary': True, 'width': 200}},
                    {'room': {'width': 200, 'labelField': 'room_id.room_no'}},
                ]
            },
            extra_defs={
                'room_type': {
                    'type': 'object',
                    'required': ['id', 'name'],
                    'properties': {
                        'id': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
                'room': {
                    'type': 'object',
                    'required': ['id', 'room_no'],
                    'properties': {
                        'id': {'type': 'string'},
                        'room_no': {'type': 'string'},
                    },
                },
            },
        )
        validate_schema(schema)  # must not raise


# ---------------------------------------------------------------------------
# (e) a list-view entity without a primary column is rejected
# ---------------------------------------------------------------------------

_MISSING_PRIMARY_MESSAGE = "has a list view but no x-display.table column with 'primary: true'"


def _product_props() -> dict:
    return {
        'id': {'type': 'string'},
        'name': {'type': 'string'},
        'code': {'type': ['string', 'null']},
    }


class TestMissingPrimaryRejected:
    def test_table_without_primary_rejected(self):
        schema = _entity_schema(
            model='product', props=_product_props(), required=['id', 'name'],
            xdisplay={'table': [{'code': {'width': 100}}]},
        )
        with pytest.raises(SchemaValidationError, match="Entity 'product'") as exc:
            validate_schema(schema)
        assert _MISSING_PRIMARY_MESSAGE in str(exc.value)

    def test_name_column_does_not_stand_in_for_primary(self):
        """A shown column literally named 'name' is not a primary."""
        schema = _entity_schema(
            model='product', props=_product_props(), required=['id', 'name'],
            xdisplay={'table': [{'name': {'width': 200}}]},
        )
        with pytest.raises(SchemaValidationError) as exc:
            validate_schema(schema)
        assert _MISSING_PRIMARY_MESSAGE in str(exc.value)

    def test_list_form_x_display_without_primary_rejected(self):
        schema = _entity_schema(
            model='product', props=_product_props(), required=['id', 'name'],
            xdisplay=[{'name': {}}],
        )
        with pytest.raises(SchemaValidationError) as exc:
            validate_schema(schema)
        assert _MISSING_PRIMARY_MESSAGE in str(exc.value)

    def test_no_x_display_at_all_rejected(self):
        """No x-display means the default table is shown, so a primary is still required."""
        schema = _entity_schema(
            model='product', props=_product_props(), required=['id', 'name'],
            xdisplay={},
        )
        with pytest.raises(SchemaValidationError) as exc:
            validate_schema(schema)
        assert _MISSING_PRIMARY_MESSAGE in str(exc.value)

    def test_other_entity_names_get_no_special_case(self):
        """role / organization / permission are checked like any other entity."""
        for model in ('role', 'organization', 'permission'):
            schema = _entity_schema(
                model=model, props=_product_props(), required=['id', 'name'],
                xdisplay={'table': [{'name': {}}]},
            )
            with pytest.raises(SchemaValidationError, match=f"Entity '{model}'"):
                validate_schema(schema)


class TestStructuralExclusionsAccepted:
    """Entities with no list view are not asked for a primary column."""

    def test_list_false_accepted(self):
        schema = _entity_schema(
            model='product', props=_product_props(), required=['id', 'name'],
            xdisplay={'table': [{'name': {}}]},
        )
        schema['definitions']['product']['x-generate'] = {'list': False}
        validate_schema(schema)  # must not raise

    def test_x_display_without_table_accepted(self):
        """A chart-only x-display has no list page."""
        schema = _entity_schema(
            model='product',
            props={
                'id': {'type': 'string'},
                'name': {'type': 'string'},
                'starts_on': {'type': 'string', 'format': 'date'},
                'amount': {'type': 'integer'},
            },
            required=['id', 'name', 'starts_on', 'amount'],
            xdisplay={'chart': {'start': 'starts_on', 'end': 'starts_on', 'value': 'amount'}},
        )
        try:
            validate_schema(schema)
        except SchemaValidationError as exc:
            assert _MISSING_PRIMARY_MESSAGE not in str(exc)

    def test_x_internal_accepted(self):
        schema = _entity_schema(
            model='product', props=_product_props(), required=['id', 'name'],
            xdisplay={'table': [{'name': {}}]},
        )
        schema['definitions']['__product']['x-internal'] = {'page': False, 'embed': False, 'api': False}
        validate_schema(schema)  # must not raise


# ---------------------------------------------------------------------------
# (f) Issue #1463: nullability comes from Prisma, not from `required`.
# A NOT NULL column with a Prisma @default is left out of `required` (input
# may omit it) but always holds a value, so it satisfies the list primary
# field and labelField checks. The properties below are derived from a real
# schema.prisma so the deriver and the validator are tested together.
# ---------------------------------------------------------------------------

_SNAPSHOT_PRISMA = """
model snapshot {
  id           String    @id @default(cuid())
  name         String
  captured_at  DateTime  @default(now()) @db.Timestamptz(0)
  sequence_no  Int       @default(1)
  reviewed_at  DateTime? @db.Timestamptz(0)
  reviewed_def DateTime? @default(now()) @db.Timestamptz(0)
}
"""


def _derived_snapshot(tmp_path) -> dict:
    from schema_deriver import derive_raw_entity, parse_prisma_schema

    path = tmp_path / 'schema.prisma'
    path.write_text(_SNAPSHOT_PRISMA, encoding='utf-8')
    model = parse_prisma_schema(path)['snapshot']
    return derive_raw_entity(
        model,
        {'name': {}, 'captured_at': {}, 'sequence_no': {}, 'reviewed_at': {}, 'reviewed_def': {}},
    )


def _run_status_schema(snapshot_raw: dict, label_field) -> dict:
    return _entity_schema(
        model='run_status',
        props={
            'id': {'type': 'string'},
            'snapshot_id': {
                'type': 'string',
                'x-relationship': {
                    'type': 'many-to-one',
                    'target': 'snapshot',
                    'labelField': label_field,
                },
            },
        },
        required=['id', 'snapshot_id'],
        xdisplay={'table': [{'snapshot': {'primary': True}}]},
        extra_defs={'snapshot': snapshot_raw},
    )


class TestNonNullableWithDefaultCountsAsValue:
    def test_now_default_labelfield_passes(self, tmp_path):
        """The issue's example: `captured_at DateTime @default(now())` in a list labelField."""
        raw = _derived_snapshot(tmp_path)
        assert 'captured_at' not in raw['required']
        validate_schema(_run_status_schema(raw, ['name', 'captured_at']))  # must not raise

    def test_now_default_string_labelfield_passes(self, tmp_path):
        validate_schema(_run_status_schema(_derived_snapshot(tmp_path), 'captured_at'))

    def test_literal_default_labelfield_passes(self, tmp_path):
        raw = _derived_snapshot(tmp_path)
        assert 'sequence_no' not in raw['required']
        validate_schema(_run_status_schema(raw, ['name', 'sequence_no']))

    def test_no_default_non_nullable_labelfield_passes(self, tmp_path):
        raw = _derived_snapshot(tmp_path)
        assert 'name' in raw['required']
        validate_schema(_run_status_schema(raw, 'name'))

    def test_nullable_labelfield_rejected(self, tmp_path):
        with pytest.raises(SchemaValidationError, match="labelField path 'reviewed_at'"):
            validate_schema(_run_status_schema(_derived_snapshot(tmp_path), ['name', 'reviewed_at']))

    def test_nullable_with_now_default_labelfield_rejected(self, tmp_path):
        """A default does not make a nullable (`DateTime?`) column non-nullable."""
        with pytest.raises(SchemaValidationError, match="labelField path 'reviewed_def'"):
            validate_schema(_run_status_schema(_derived_snapshot(tmp_path), 'reviewed_def'))

    def test_literal_default_scalar_primary_passes(self, tmp_path):
        raw = _derived_snapshot(tmp_path)
        schema = _entity_schema(
            model='snapshot',
            props=raw['properties'],
            required=raw['required'],
            xdisplay={'table': [{'sequence_no': {'primary': True}}]},
        )
        validate_schema(schema)  # must not raise

    def test_nullable_scalar_primary_rejected(self, tmp_path):
        raw = _derived_snapshot(tmp_path)
        schema = _entity_schema(
            model='snapshot',
            props=raw['properties'],
            required=raw['required'],
            xdisplay={'table': [{'reviewed_at': {'primary': True}}]},
        )
        with pytest.raises(SchemaValidationError, match="list primary field 'reviewed_at'"):
            validate_schema(schema)

    def test_fk_primary_with_dynamic_default_passes(self):
        """FK primary (`{primary}_id`) is checked with the same rule."""
        schema = _entity_schema(
            model='order',
            props={
                'id': {'type': 'string'},
                'customer_id': {
                    'type': 'string',
                    '_prisma_dynamic_default': True,
                    'x-relationship': {
                        'type': 'many-to-one',
                        'target': 'customer',
                        'labelField': 'name',
                    },
                },
            },
            required=['id'],
            xdisplay={'table': [{'customer': {'primary': True}}]},
            extra_defs={
                'customer': {
                    'type': 'object',
                    'required': ['id', 'name'],
                    'properties': {'id': {'type': 'string'}, 'name': {'type': 'string'}},
                },
            },
        )
        validate_schema(schema)  # must not raise


# ---------------------------------------------------------------------------
# (g) Issues #1484 / #1485: a date, date-time or time column is not a
# supported list primary column, even when it always has a value.
# ---------------------------------------------------------------------------

class TestDatePrimaryRejected:
    @pytest.mark.parametrize('fmt', ['date', 'date-time', 'time'])
    def test_required_date_family_primary_rejected(self, fmt):
        schema = _entity_schema(
            model='snapshot',
            props={
                'id': {'type': 'string'},
                'snapshot_date': {'type': 'string', 'format': fmt},
            },
            required=['id', 'snapshot_date'],
            xdisplay={'table': [{'snapshot_date': {'primary': True}}]},
        )
        with pytest.raises(
            SchemaValidationError,
            match=f"list primary field 'snapshot_date' has format '{fmt}'",
        ):
            validate_schema(schema)

    def test_derived_datetime_with_default_primary_rejected(self, tmp_path):
        """A Prisma DateTime is derived as format: date-time and is rejected too."""
        raw = _derived_snapshot(tmp_path)
        schema = _entity_schema(
            model='snapshot',
            props=raw['properties'],
            required=raw['required'],
            xdisplay={'table': [{'captured_at': {'primary': True}}]},
        )
        with pytest.raises(SchemaValidationError, match="has format 'date-time'"):
            validate_schema(schema)

    def test_date_column_beside_text_primary_passes(self):
        schema = _entity_schema(
            model='snapshot',
            props={
                'id': {'type': 'string'},
                'name': {'type': 'string'},
                'snapshot_date': {'type': 'string', 'format': 'date'},
            },
            required=['id', 'name', 'snapshot_date'],
            xdisplay={'table': [{'name': {'primary': True}}, {'snapshot_date': {}}]},
        )
        validate_schema(schema)  # must not raise
