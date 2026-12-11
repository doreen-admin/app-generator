"""
Issue #1494: the generated UI spec and x-autocomplete-context.

- A form fill puts every field an `x-autocomplete-context` names before the field that names it,
  whatever the declaration order; an optional context field of a required picker is filled by the
  minimal create too. In a cycle the member met first in form order is filled last.
- Every foreign-key picker the form fills is filled with cy.pickRelation (choose the prepared row
  when the picker offers it, otherwise an option it shows), and the view page checks it with
  cy.checkRelationField (expects the label that was chosen).

Issue #1495: populate<Entity>Data calls afterDependencies() for the rows it makes per record.

The Cypress commands themselves run in the child-datagrid-e2e-gate (fixture entity ac_run).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generators_test import helper_context, order_by_autocomplete_context, spec_context  # noqa: E402
from test_custom_component_ui_spec_skip import CFG, _env  # noqa: E402


def _fk(target: str, context: list | None = None) -> dict:
    prop = {'type': 'string', 'x-relationship': {'type': 'many-to-one', 'target': target, 'labelField': 'name'}}
    if context is not None:
        prop['x-autocomplete-context'] = context
    return prop


def _named(name: str) -> dict:
    return {
        'type': 'object',
        'required': ['id', 'name'],
        'properties': {'id': {'type': 'string'}, 'name': {'type': 'string'}},
        'x-display': {'table': [{'name': {'primary': True}}]},
    }


def _schema(plan_required: bool = True, param_context: list | None = None) -> dict:
    """run: param_id (names version_id), version_id (names plan_id), plan_id, declared in that
    reverse order."""
    required = ['id', 'name', 'version_id'] + (['plan_id'] if plan_required else [])
    return {'definitions': {
        'plan': _named('plan'),
        'version': _named('version'),
        'param': _named('param'),
        'run': {
            'type': 'object',
            'required': required,
            'properties': {
                'id': {'type': 'string'},
                'name': {'type': 'string'},
                'param_id': _fk('param', param_context if param_context is not None else ['version_id']),
                'version_id': _fk('version', ['plan_id']),
                'plan_id': _fk('plan'),
            },
            'x-display': {'table': [{'name': {'primary': True}}]},
        },
    }}


def _spec(schema: dict) -> str:
    ctx = spec_context('run', [], schema, 'run', 'run', CFG)
    return _env().get_template('test_spec.cy.ts.jinja2').render(**ctx)


def _test_body(text: str, title_start: str) -> str:
    start = text.index(f"it('{title_start}")
    end = text.find("\n    it('", start + 1)
    return text[start:end if end != -1 else len(text)]


def _order(body: str, *labels: str) -> list[int]:
    return [body.index(f"cy.pickRelation('{label}'") for label in labels]


# --- fill order ----------------------------------------------------------------

def test_full_create_fills_the_context_before_the_field_that_names_it():
    body = _test_body(_spec(_schema()), '2.2')
    plan, version, param = _order(body, 'Plan', 'Version', 'Param')
    assert plan < version < param, body


def test_minimal_create_fills_the_context_first():
    body = _test_body(_spec(_schema()), '2.1')
    plan, version = _order(body, 'Plan', 'Version')
    assert plan < version, body
    assert "cy.pickRelation('Param'" not in body, body  # optional, not named by a required field


def test_minimal_create_adds_an_optional_context_field_of_a_required_picker():
    body = _test_body(_spec(_schema(plan_required=False)), '2.1')
    plan, version = _order(body, 'Plan', 'Version')
    assert plan < version, body
    # The view page checks the required fields only.
    assert "cy.checkRelationField('Version'" in body, body
    assert "cy.checkRelationField('Plan'" not in body, body


def test_required_field_test_does_not_refill_the_field_it_leaves_out():
    text = _spec(_schema())
    body = _test_body(text, '5.1')
    # 5.1 leaves out `name` and fills the rest in dependency order.
    plan, version = _order(body, 'Plan', 'Version')
    assert plan < version, body


def test_without_context_the_form_order_is_kept():
    fields = [
        {'prop_name': 'b', 'autocomplete_context': []},
        {'prop_name': 'a', 'autocomplete_context': []},
    ]
    assert [f['prop_name'] for f in order_by_autocomplete_context(fields)] == ['b', 'a']


def test_chain_is_ordered_transitively_and_a_cycle_is_broken_at_the_first_member():
    fields = [
        {'prop_name': 'c', 'autocomplete_context': ['b']},
        {'prop_name': 'x', 'autocomplete_context': []},
        {'prop_name': 'b', 'autocomplete_context': ['a']},
        {'prop_name': 'a', 'autocomplete_context': []},
    ]
    assert [f['prop_name'] for f in order_by_autocomplete_context(fields)] == ['a', 'b', 'c', 'x']
    cycle = [
        {'prop_name': 'p', 'autocomplete_context': ['q']},
        {'prop_name': 'q', 'autocomplete_context': ['p']},
    ]
    assert [f['prop_name'] for f in order_by_autocomplete_context(cycle)] == ['q', 'p']


def test_context_pool_adds_a_named_field_but_never_a_readonly_one():
    fields = [{'prop_name': 'v', 'autocomplete_context': ['p', 'r']}]
    pool = [
        {'prop_name': 'p', 'autocomplete_context': []},
        {'prop_name': 'r', 'autocomplete_context': [], 'readonly': True},
        {'prop_name': 'z', 'autocomplete_context': []},
    ]
    assert [f['prop_name'] for f in order_by_autocomplete_context(fields, pool)] == ['p', 'v']


# --- choose from what the picker shows ------------------------------------------

def test_every_form_picker_is_filled_with_pick_relation_and_checked_by_the_chosen_label():
    text = _spec(_schema())
    body = _test_body(text, '2.2')
    for label, var in (('Plan', 'plan'), ('Version', 'version'), ('Param', 'param')):
        assert f"cy.pickRelation('{label}', deps.{var}.name);" in body, body
        assert f"cy.checkRelationField('{label}', deps.{var}.name);" in body, body
    assert "cy.selectAutocomplete('Plan'" not in text, text


def test_a_picker_without_context_is_filled_the_same_way():
    """Any target's autocomplete_filter.ts can narrow its picker, with or without the key."""
    text = _spec(_schema(param_context=[]))
    assert "cy.pickRelation('Param', deps.param.name);" in _test_body(text, '2.2'), text


# --- afterDependencies() per record (Issue #1495) --------------------------------

def test_populate_data_calls_the_hook_with_the_rows_made_for_each_record():
    schema = {'definitions': {
        'unit': _named('unit'),
        'slot': {
            'type': 'object',
            'required': ['id', 'unit_id'],
            'properties': {'id': {'type': 'string'}, 'unit_id': _fk('unit'), 'note': {'type': ['string', 'null']}},
            # The primary display field is the foreign key, so every record gets its own unit row.
            'x-display': {'table': [{'unit': {'primary': True}}, {'note': {}}]},
        },
    }}
    ctx = helper_context('slot', [], schema, 'slot', 'slot', CFG)
    text = _env().get_template('test_helper.ts.jinja2').render(**ctx)
    data_fn = text[text.index('export async function populateSlotData('):]
    data_fn = data_fn[:data_fn.index('\n}\n')]
    assert "await _afterDeps('record', { unit: unitItem });" in data_fn, data_fn
    assert data_fn.index("_afterDeps('record'") < data_fn.index('prisma.slot.create(')
    full_fn = text[text.index('export async function populateSlotFullData('):]
    full_fn = full_fn[:full_fn.index('\n}\n')]
    assert "await _afterDeps('record', { ...deps, unit: unitItem });" in full_fn, full_fn
