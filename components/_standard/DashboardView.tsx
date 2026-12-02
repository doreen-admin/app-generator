'use client';

import Box from '@mui/material/Box';
import Typography from '@mui/material/Typography';
import { useTranslations } from 'next-intl';
import DashboardWidget, { WidgetConfig } from './DashboardWidget';
import type { ChartType, StackMode } from './DashboardChart';
import type { BucketGranularity } from '@/lib/dashboard/aggregate-core';
import type { ModelPermissions } from '@/lib/authz';

type WidgetConfigInput = {
  id: string;
  name: string;
  order?: number;
  entity_name: string;
  chart_type: ChartType;
  group_by_field: string;
  filter_conditions?: unknown[] | null;
  stack_mode?: StackMode | null;
  series_field?: string | null;
  group_by_bucket?: BucketGranularity | null;
  timezone?: string | null;
  [key: string]: unknown;
};

type Props = {
  src: {
    id?: string;
    name?: string;
    widgets?: WidgetConfigInput[] | null;
  };
  permissions?: ModelPermissions;
  currentUserRoleIds?: string[];
  currentUserId?: string | null;
};

export default function DashboardView({ src }: Props) {
  const t = useTranslations('DashboardView');
  const widgets = (src.widgets ?? []).slice().sort((a, b) => (a.order ?? 0) - (b.order ?? 0));

  if (widgets.length === 0) {
    return (
      <Box sx={{ mt: 2 }}>
        <Typography variant="caption" color="textSecondary">
          {t('noWidgets')}
        </Typography>
      </Box>
    );
  }

  return (
    <Box
      sx={{
        mt: 2,
        display: 'grid',
        gridTemplateColumns: { xs: '1fr', md: 'repeat(2, 1fr)' },
        gap: 2,
      }}
    >
      {widgets.map((w) => <DashboardWidget key={w.id} widget={w as WidgetConfig} />)}
    </Box>
  );
}
