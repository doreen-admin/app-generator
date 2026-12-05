'use client';

// Fixture component (security-matrix-e2e-gate, Issue #1465): replaces the generated read-only grid of
// sx_account.sx_contacts on the view page (`x-custom-component` target `view` on the child array property).
// The page passes the loaded rows, the grid's column definitions and the title.
interface Props {
  fields: ReadonlyArray<Record<string, unknown>>;
  columns?: ReadonlyArray<{ field: string }>;
  title?: string;
}

export default function SxContactsView({ fields, columns = [], title }: Props) {
  return (
    <section data-testid="sx_account-sx_contacts-view">
      <h2>{title}</h2>
      <ul>
        {fields.map((row) => (
          <li key={String(row.id)}>{columns.map((c) => String(row[c.field] ?? '')).join(' / ')}</li>
        ))}
      </ul>
    </section>
  );
}
