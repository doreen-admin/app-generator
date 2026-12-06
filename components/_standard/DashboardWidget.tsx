'use client';

import { useEffect, useMemo, useReducer } from 'react';
import Card from '@mui/material/Card';
import CardHeader from '@mui/material/CardHeader';
import CardContent from '@mui/material/CardContent';
import Typography from '@mui/material/Typography';
import Skeleton from '@mui/material/Skeleton';
import { useMessages, useTranslations } from 'next-intl';
import IconButton from '@mui/material/IconButton';
import Tooltip from '@mui/material/Tooltip';
import DownloadIcon from '@mui/icons-material/Download';
import DashboardChart, { ChartDatum, ChartType, StackMode } from './DashboardChart';
import { aggregateForWidget, AggregateOutput, FilterCondition, BucketGranularity } from '@/lib/dashboard/aggregate';
import { findChartProblems, findOutputProblems, summedField, type WidgetProblem } from '@/lib/dashboard/widget-problem';
import { useProblemMessage, useDashboardNameLabels } from '@/components/dashboard/widget-problem-message';
import { findDashboardEntity } from '@/components/dashboard/catalog-source';
import { localizeOutput, type LabelTranslators } from '@/lib/dashboard/localize-output';

export type { FilterCondition };

export type WidgetConfig = {
  id: string;
  name: string;
  order: number;
  entity_name: string;
  chart_type: ChartType;
  group_by_field: string;
  // The widget's filter: a list of conditions, ANDed (lib/dashboard/filter-conditions.ts).
  filter_conditions?: FilterCondition[] | null;
  stack_mode?: StackMode | null;
  series_field?: string | null;        // required when stack_mode is set
  group_by_bucket?: BucketGranularity | null;
  // Timezone enum member (e.g. 'asia_tokyo'); only meaningful for a date-time group_by_field.
  timezone?: string | null;
  // What each record adds (Issue #1473): 1 ('count', the default) or the value of value_field ('sum').
  aggregate?: 'count' | 'sum' | null;
  value_field?: string | null;
};

// chart_type/stack_mode/group_by_bucket are Prisma nativeEnum columns (cmd_446 Class A) —
// the DB value already IS the label ('pie', 'grouped', 'week', ...), so these are just
// null-coalescing passthroughs, not index-to-label lookups.
function normalizeChartType(raw: ChartType): ChartType {
  return raw;
}

function normalizeStackMode(raw: StackMode | null | undefined): StackMode | undefined {
  return raw ?? undefined;
}

function normalizeBucketGranularity(raw: BucketGranularity | null | undefined): BucketGranularity | undefined {
  return raw ?? undefined;
}

// Download filtered+grouped data as a UTF-8 BOM CSV (Excel-compatible).
function exportToCSV(output: AggregateOutput, widgetName: string, headers: { label: string; count: string; category: string }): void {
  let csvContent: string;
  if (output.kind === 'single') {
    const header = `${headers.label},${headers.count}`;
    const rows = output.data.map(
      (d) => `"${d.label.replace(/"/g, '""')}",${d.count}`,
    );
    csvContent = [header, ...rows].join('\n');
  } else {
    const seriesCols = output.series
      .map((s) => `"${s.label.replace(/"/g, '""')}"`)
      .join(',');
    const header = `${headers.category},${seriesCols}`;
    const rows = output.categories.map((cat, i) => {
      const values = output.series.map((s) => s.data[i] ?? 0).join(',');
      return `"${cat.replace(/"/g, '""')}",${values}`;
    });
    csvContent = [header, ...rows].join('\n');
  }
  const bom = '﻿'; // UTF-8 BOM for Excel auto-detect
  const blob = new Blob([bom + csvContent], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${widgetName.replace(/[^a-z0-9]/gi, '_')}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

const EMPTY_OUTPUT: AggregateOutput = { kind: 'single', data: [] };

// `problem` is why the chart cannot be drawn (a setting to fix); `failed` is an unexpected load failure.
type State = { output: AggregateOutput; problem: WidgetProblem | null; failed: boolean; loading: boolean };
type Action =
  | { type: 'start' }
  | { type: 'success'; output: AggregateOutput }
  | { type: 'problem'; problem: WidgetProblem }
  | { type: 'failed' };

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'start': return { output: state.output, problem: null, failed: false, loading: true };
    case 'success': return { output: action.output, problem: null, failed: false, loading: false };
    case 'problem': return { output: EMPTY_OUTPUT, problem: action.problem, failed: false, loading: false };
    case 'failed': return { output: EMPTY_OUTPUT, problem: null, failed: true, loading: false };
  }
}

// Stable string key for conditions[] used as useEffect dependency.
function conditionsKey(conditions: FilterCondition[] | null | undefined): string {
  return conditions && conditions.length > 0 ? JSON.stringify(conditions) : '';
}

export default function DashboardWidget({ widget }: { widget: WidgetConfig }) {
  const tz = useTranslations('Timezone');
  const tp = useTranslations('DashboardWidgetProblem');
  const tv = useTranslations('DashboardView');
  const messages = useMessages() as Record<string, Record<string, unknown> | undefined>;
  const { entityLabel, fieldLabel } = useDashboardNameLabels();
  const problemMessage = useProblemMessage();
  const [{ output, problem, failed, loading }, dispatch] = useReducer(reducer, { output: EMPTY_OUTPUT, problem: null, failed: false, loading: true });

  // Settings that contradict each other are known without asking the server.
  const [configProblem] = findChartProblems(widget);
  const validationError = configProblem ?? null;
  const activeConditions = widget.filter_conditions && widget.filter_conditions.length > 0 ? widget.filter_conditions : null;
  const condKey = conditionsKey(activeConditions);

  useEffect(() => {
    if (validationError) return;
    let cancelled = false;
    dispatch({ type: 'start' });
    // series_field applies for stack_mode (bar/column) or group_by_bucket (line)
    const seriesField =
      (widget.group_by_bucket != null || widget.stack_mode != null) && widget.series_field
        ? widget.series_field
        : undefined;
    const groupByBucket = normalizeBucketGranularity(widget.group_by_bucket);
    aggregateForWidget(
      widget.entity_name,
      widget.group_by_field,
      seriesField,
      activeConditions ?? undefined,
      groupByBucket,
      widget.timezone ?? undefined,
      { aggregate: widget.aggregate ?? 'count', value_field: widget.value_field || null },
    )
      .then((result) => {
        if (cancelled) return;
        if (!result.ok) {
          dispatch({ type: 'problem', problem: result.problem });
          return;
        }
        // A sum can be negative, which a pie chart or a normalized stack cannot draw (Issue #1473).
        const [drawProblem] = findOutputProblems(widget, result.output);
        dispatch(drawProblem ? { type: 'problem', problem: drawProblem } : { type: 'success', output: result.output });
      })
      .catch(() => { if (!cancelled) dispatch({ type: 'failed' }); });
    return () => { cancelled = true; };
  }, [widget.entity_name, widget.group_by_field, widget.stack_mode, widget.series_field, widget.group_by_bucket, widget.timezone, widget.chart_type, widget.aggregate, widget.value_field, validationError, condKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // Category and series labels arrive as fixed tokens / raw values; show them as the lists and forms do.
  const localized = useMemo(() => {
    const fields = findDashboardEntity(widget.entity_name)?.groupable_fields ?? [];
    const groupField = fields.find((f) => f.name === widget.group_by_field);
    const seriesField = widget.series_field ? fields.find((f) => f.name === widget.series_field) : undefined;
    const tr: LabelTranslators = {
      yes: tv('yes'),
      no: tv('no'),
      unspecified: tv('unspecified'),
      unknown: tv('unknown'),
      unnamed: tv('unnamed'),
      enumLabel: (ns, key) => {
        const label = messages[ns]?.[key];
        return typeof label === 'string' ? label : undefined;
      },
    };
    return localizeOutput(output, groupField, seriesField, tr);
  }, [output, widget.entity_name, widget.group_by_field, widget.series_field, tv, messages]);

  const chartType = normalizeChartType(widget.chart_type);
  const stackMode = normalizeStackMode(widget.stack_mode);
  // What the values are: record counts, or the sums of the value field.
  const summed = summedField(widget);
  const valueLabel = summed ? tv('sumOf', { field: fieldLabel(summed, widget.entity_name) }) : tv('count');

  function renderChart() {
    if (localized.kind === 'multi') {
      if (chartType === 'line') {
        // Time series multi-series line chart (group_by_bucket + series_field)
        return <DashboardChart type="line" multiSeries={localized} />;
      }
      if (stackMode && (chartType === 'column' || chartType === 'bar')) {
        return (
          <DashboardChart
            type={chartType}
            multiSeries={localized}
            stackMode={stackMode}
          />
        );
      }
    }
    // Single-series fallback (also covers line without series_field)
    const singleData: ChartDatum[] = localized.kind === 'single' ? localized.data : [];
    return <DashboardChart type={chartType} data={singleData} valueLabel={valueLabel} />;
  }

  const hasData =
    !loading && !problem && !failed && !validationError &&
    (output.kind === 'single' ? output.data.length > 0 : output.categories.length > 0);

  return (
    <Card variant="outlined" sx={{ width: '100%' }}>
      <CardHeader
        title={widget.name}
        // A non-UTC zone is named in the subheader so the buckets are never ambiguous.
        subheader={(() => {
          const entity = entityLabel(widget.entity_name);
          const field = fieldLabel(widget.group_by_field, widget.entity_name);
          const value = summed ? fieldLabel(summed, widget.entity_name) : '';
          // A non-UTC zone is named so the buckets are never ambiguous; a sum names the field it adds up.
          if (!loading && !problem && !failed && output.timezone) {
            const zone = tz(output.timezone);
            return summed ? tv('subtitleSumWithZone', { entity, field, value, zone }) : tv('subtitleWithZone', { entity, field, zone });
          }
          return summed ? tv('subtitleSum', { entity, field, value }) : tv('subtitle', { entity, field });
        })()}
        titleTypographyProps={{ variant: 'subtitle1' }}
        subheaderTypographyProps={{ variant: 'caption' }}
        action={
          hasData ? (
            <Tooltip title={tv('exportCsv')}>
              <IconButton
                size="small"
                onClick={() => exportToCSV(localized, widget.name, { label: tv('csvLabel'), count: summed ? valueLabel : tv('csvCount'), category: tv('csvCategory') })}
                aria-label={tv('exportCsv')}
              >
                <DownloadIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          ) : undefined
        }
      />
      <CardContent>
        {validationError ? (
          <Typography color="error" variant="caption">{problemMessage(validationError)}</Typography>
        ) : loading ? (
          <Skeleton variant="rectangular" height={240} />
        ) : problem ? (
          <Typography color="error" variant="caption">{problemMessage(problem)}</Typography>
        ) : failed ? (
          <Typography color="error" variant="caption">{tp('loadFailed')}</Typography>
        ) : !hasData ? (
          // Nothing matches: an answer, not an error.
          <Typography color="text.secondary" variant="caption">{tp('noMatchingData')}</Typography>
        ) : (
          renderChart()
        )}
      </CardContent>
    </Card>
  );
}
