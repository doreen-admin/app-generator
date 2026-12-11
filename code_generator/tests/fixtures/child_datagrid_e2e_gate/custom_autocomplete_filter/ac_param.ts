// Hand-written autocomplete filter for the ac_param fixture entity. Copied by
// scripts/compose_child_datagrid_e2e_fixture.py to lib/ac_param/autocomplete_filter.ts in the
// disposable app copy, before generate-code, so the write-once stub is not written.
//
// On ac_run's form (x-autocomplete-context: [ac_version_id]) the parameter-set picker offers only
// the parameter sets linked to the chosen version (the ac_version.ac_params many-to-many), and
// nothing while no version is chosen.
export type AutocompleteFilterContext = {
  callerEntity?: string;
  formValues?: Record<string, unknown>;
};

export function filterAutocompleteOptions(context: AutocompleteFilterContext): Record<string, unknown> {
  if (context.callerEntity !== 'ac_run') return {};
  const versionId = context.formValues?.ac_version_id;
  if (typeof versionId !== 'string' || versionId === '') return { id: { in: [] } };
  return { ac_versions: { some: { id: versionId } } };
}
