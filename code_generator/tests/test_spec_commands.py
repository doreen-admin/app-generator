"""
Tests for generators_test.gen_assert_commands() and gen_fill_commands().

Focuses on:
- Self-referencing FK fields use prop-stem dep var name for the expected value
  (e.g. parent_id → dep var 'parent' → 'Test Parent', not 'Test Procedure')
- Non-self-ref FK fields fall back to dep_target title when fk_dep_vars absent
- fill/assert symmetry: both functions apply fk_dep_vars the same way
"""
import pytest
from generators_test import gen_assert_commands, gen_fill_commands


# ---------------------------------------------------------------------------
# Minimal field-meta helpers
# ---------------------------------------------------------------------------

def _fk_field(prop_name: str, dep_target: str, label: str | None = None) -> dict:
    return {
        'prop_name': prop_name,
        'label': label or prop_name.replace('_id', '').replace('_', ' ').title(),
        'category': 'autocomplete',
        'dep_target': dep_target,
    }


def _text_field(prop_name: str, label: str | None = None) -> dict:
    return {
        'prop_name': prop_name,
        'label': label or prop_name.replace('_', ' ').title(),
        'category': 'text',
        'dep_target': None,
    }


# ---------------------------------------------------------------------------
# gen_assert_commands
# ---------------------------------------------------------------------------

class TestGenAssertCommandsSelfRefFK:
    """Self-ref FK (e.g. procedure.parent_id → procedure) must use prop-stem title."""

    def test_self_ref_fk_uses_prop_stem_title(self):
        fields = [_fk_field('parent_id', 'procedure', 'Parent')]
        fk_dep_vars = {'parent_id': 'parent'}
        cmds = gen_assert_commands(fields, 'Procedure', '  ', fk_dep_vars)
        assert cmds == ["  cy.checkRelationField('Parent', deps.parent.name);"]

    def test_self_ref_fk_without_dep_vars_falls_back_to_entity_title(self):
        fields = [_fk_field('parent_id', 'procedure', 'Parent')]
        cmds = gen_assert_commands(fields, 'Procedure', '  ', fk_dep_vars=None)
        # fallback: to_title_case(dep_target) = 'Procedure'
        assert cmds == ["  cy.checkRelationField('Parent', 'Test Procedure A');"]

    def test_assignee_fk_uses_prop_stem_title(self):
        """assignee_id → user_account, but dep var is 'assignee' → 'Test Assignee A'."""
        fields = [_fk_field('assignee_id', 'user_account', 'Assignee')]
        fk_dep_vars = {'assignee_id': 'assignee'}
        cmds = gen_assert_commands(fields, 'Procedure', '  ', fk_dep_vars)
        assert cmds == ["  cy.checkRelationField('Assignee', deps.assignee.name);"]


class TestGenAssertCommandsNormalFK:
    """Normal FK (different entity, no renaming) still works correctly."""

    def test_normal_fk_with_dep_var_matching_stem(self):
        fields = [_fk_field('product_id', 'product', 'Product')]
        fk_dep_vars = {'product_id': 'product'}
        cmds = gen_assert_commands(fields, 'Order', '  ', fk_dep_vars)
        assert cmds == ["  cy.checkRelationField('Product', deps.product.name);"]

    def test_normal_fk_without_dep_vars_uses_target_title(self):
        fields = [_fk_field('product_id', 'product', 'Product')]
        cmds = gen_assert_commands(fields, 'Order', '  ')
        assert cmds == ["  cy.checkRelationField('Product', 'Test Product A');"]

    def test_snake_case_target_titlecased(self):
        fields = [_fk_field('feature_story_id', 'feature_story', 'Feature Story')]
        cmds = gen_assert_commands(fields, 'Task', '  ')
        assert cmds == ["  cy.checkRelationField('Feature Story', 'Test Feature Story A');"]

    def test_text_field_is_unaffected(self):
        fields = [_text_field('name', 'Name')]
        cmds = gen_assert_commands(fields, 'Procedure', '  ')
        assert cmds == ["  cy.checkField('Name', 'Test Procedure');"]

    def test_overridden_labelfield_column_expects_the_dependency_value(self):
        # Issue #1486: a helper_custom.ts dependencyValues() override can change a
        # labelField column (e.g. version_no), which a title fixed at generation
        # time cannot see; expect the label of the row the helper created.
        schema = {'definitions': {'test_case_version': {
            'type': 'object', 'required': ['id', 'title'],
            'properties': {'id': {'type': 'string'}, 'version_no': {'type': ['integer', 'null']},
                           'title': {'type': 'string'}},
        }}}
        field = {**_fk_field('test_case_version_id', 'test_case_version', 'Test Case Version'),
                 'dep_label_field': ['version_no', 'title']}
        cmds = gen_assert_commands([field], 'Test Case Run', '  ',
                                   {'test_case_version_id': 'testCaseVersion'}, schema=schema)
        assert cmds == ["  cy.checkRelationField('Test Case Version', deps.testCaseVersion.name);"]

    def test_fk_labelled_by_row_id_expects_the_dependency_value(self):
        # A database-generated id cannot match a fixed title, so the assertion
        # uses the same value the autocomplete was filled with.
        field = {**_fk_field('step_id', 'step', 'Step'), 'dep_label_field': 'id'}
        cmds = gen_assert_commands([field], 'Step Version', '  ', {'step_id': 'step'})
        assert cmds == ["  cy.checkRelationField('Step', deps.step.name);"]


# ---------------------------------------------------------------------------
# fill/assert symmetry for self-ref FK
# ---------------------------------------------------------------------------

class TestFillAssertSymmetry:
    """gen_fill_commands and gen_assert_commands must agree on the dep var/title."""

    def test_fill_uses_same_dep_var_as_assert(self):
        fields = [_fk_field('parent_id', 'procedure', 'Parent')]
        fk_dep_vars = {'parent_id': 'parent'}
        fill_cmds = gen_fill_commands(fields, 'Procedure', '  ', fk_dep_vars)
        assert_cmds = gen_assert_commands(fields, 'Procedure', '  ', fk_dep_vars)
        # both reference the row the populate helper created (Issue #1486)
        assert "deps.parent.name" in fill_cmds[0]
        assert "deps.parent.name" in assert_cmds[0]


class TestGenAssertCommandsSecondFKToSameTarget:
    """Two FKs to one target whose label is not the bare `name` field.

    The populate helper names each dependency row after its foreign-key stem, so
    the expected label of the second FK must follow its own stem rather than
    repeat the first FK's value.
    """

    @staticmethod
    def _schema() -> dict:
        return {
            'definitions': {
                'parameter': {
                    'type': 'object',
                    'required': ['id', 'title', 'name'],
                    'properties': {
                        'id': {'type': 'string'},
                        'title': {'type': 'string'},
                        'name': {'type': 'string'},
                    },
                },
            },
        }

    @staticmethod
    def _field(prop_name: str, label: str) -> dict:
        field = _fk_field(prop_name, 'parameter', label)
        field['dep_label_field'] = ['title', 'name']
        return field

    def test_each_fk_expects_its_own_stem_title(self):
        fields = [
            self._field('parameter_id', 'Parameter'),
            self._field('source_parameter_id', 'Source Parameter'),
        ]
        fk_dep_vars = {'parameter_id': 'parameter', 'source_parameter_id': 'sourceParameter'}
        cmds = gen_assert_commands(fields, 'Step Argument', '', fk_dep_vars, schema=self._schema())
        assert cmds == [
            "cy.checkRelationField('Parameter', deps.parameter.name);",
            "cy.checkRelationField('Source Parameter', deps.sourceParameter.name);",
        ]

    def test_single_fk_to_target_is_unchanged(self):
        fields = [self._field('parameter_id', 'Parameter')]
        cmds = gen_assert_commands(
            fields, 'Step Argument', '', {'parameter_id': 'parameter'}, schema=self._schema()
        )
        assert cmds == ["cy.checkRelationField('Parameter', deps.parameter.name);"]

    def test_without_dep_vars_falls_back_to_target_title(self):
        fields = [self._field('source_parameter_id', 'Source Parameter')]
        cmds = gen_assert_commands(fields, 'Step Argument', '', None, schema=self._schema())
        assert cmds == ["cy.checkRelationField('Source Parameter', 'Test Title A Test Parameter A');"]
