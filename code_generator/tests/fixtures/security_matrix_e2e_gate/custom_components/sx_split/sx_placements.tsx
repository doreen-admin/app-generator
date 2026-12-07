'use client';

// Fixture component (security-matrix-e2e-gate, Issues #1465 / #1466): replaces the generated grid of
// sx_split.sx_placements on the edit form (`x-custom-component: {target: [upsert, view]}`). It keeps the grid's
// contract: the rows as loaded, a new-row factory, the grid's column definitions, and a ref handle whose
// getFields() the form reads on submit (docs/knowledge/code-generation-custom-extensions.md).
import { forwardRef, useImperativeHandle, useState } from 'react';
import type { GridRowsProp } from '@/components/ui/data';

interface Props {
  initialFields?: GridRowsProp;
  createNewRow: () => Record<string, unknown>;
  columns?: Array<{ field: string }>;
  title?: string;
}

export interface SxPlacementsHandle {
  getFields: () => GridRowsProp;
}

const SxPlacements = forwardRef<SxPlacementsHandle, Props>(function SxPlacements({ initialFields = [], createNewRow, columns = [], title }, ref) {
  const [rows, setRows] = useState<GridRowsProp>(initialFields);
  useImperativeHandle(ref, () => ({ getFields: () => rows }), [rows]);
  return (
    <section data-testid="sx_split-sx_placements-editor" data-columns={columns.map((c) => c.field).join(',')}>
      <h2>{title}</h2>
      <p>{rows.length}</p>
      <button type="button" onClick={() => setRows([...rows, createNewRow() as GridRowsProp[number]])}>
        Add
      </button>
    </section>
  );
});

export default SxPlacements;
