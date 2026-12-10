// Hand-written autocomplete filter for the ac_version fixture entity. Copied by
// scripts/compose_child_datagrid_e2e_fixture.py to lib/ac_version/autocomplete_filter.ts in the
// disposable app copy, before generate-code, so the write-once stub is not written.
//
// On ac_run's form (x-autocomplete-context: [ac_plan_id]) the version picker offers only the
// versions of the chosen plan, and nothing while no plan is chosen.
export type AutocompleteFilterContext = {
  callerEntity?: string;
  formValues?: Record<string, unknown>;
};

export function filterAutocompleteOptions(context: AutocompleteFilterContext): Record<string, unknown> {
  if (context.callerEntity !== 'ac_run') return {};
  const planId = context.formValues?.ac_plan_id;
  if (typeof planId !== 'string' || planId === '') return { id: { in: [] } };
  return { ac_plan_id: planId };
}
