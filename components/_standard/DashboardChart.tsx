'use client';

import { PieChart } from '@mui/x-charts/PieChart';
import { BarChart } from '@mui/x-charts/BarChart';
import { LineChart } from '@mui/x-charts/LineChart';
import Box from '@mui/material/Box';
import Typography from '@mui/material/Typography';
import { useTranslations } from 'next-intl';

// column = vertical bar; bar = horizontal bar; line = time series (Phase 4)
export type ChartType = 'pie' | 'column' | 'bar' | 'line';
export type ChartDatum = { label: string; count: number };
export type StackMode = 'grouped' | 'stacked' | 'standardized';
export type MultiSeriesData = { categories: string[]; series: { label: string; data: number[] }[] };

type SingleSeriesProps = {
  type: ChartType;
  data: ChartDatum[];
  multiSeries?: undefined;
  stackMode?: undefined;
  height?: number;
  /** What the values are, the line's series label: "Count", or "Sum of <field>" (Issue #1473). */
  valueLabel?: string;
};

// bar / column multi-series with stack_mode
type MultiSeriesBarColumnProps = {
  type: 'column' | 'bar';
  data?: undefined;
  multiSeries: MultiSeriesData;
  stackMode: StackMode;
  height?: number;
  valueLabel?: undefined;
};

// line chart multi-series (time series from group_by_bucket + series_field)
type MultiSeriesLineProps = {
  type: 'line';
  data?: undefined;
  multiSeries: MultiSeriesData;
  stackMode?: undefined;
  height?: number;
  valueLabel?: undefined;
};

type Props = SingleSeriesProps | MultiSeriesBarColumnProps | MultiSeriesLineProps;

// Category axes (Issues #1461, #1462).
// - The axis data are the category indices, and `valueFormatter` shows the label. MUI X Charts' band scale drops a
//   value it already has, so two categories with the same label would become one band, with the bars drawn on top of
//   each other and the tooltip reading another category's numbers. Indices are always unique.
// - A horizontal axis (column chart X axis, line chart X axis) sizes itself to the measured labels (`height: 'auto'`).
//   With the default 25px a tick label gets about 16px of height, and a font whose line is taller makes MUI ellipsize
//   every label to ''. Long labels are rotated and shortened on the tick, so the axis stays small; the tooltip shows the
//   full label.
export const TICK_LABEL_MAX_CHARS = 16;
export const ROTATE_TICK_LABELS_OVER_CHARS = 8;

const charCount = (text: string) => Array.from(text).length;

/** The label shown on an axis tick: at most TICK_LABEL_MAX_CHARS characters, the last being '…' when cut. */
export function shortenTickLabel(label: string, max = TICK_LABEL_MAX_CHARS): string {
  const chars = Array.from(label);
  return chars.length > max ? `${chars.slice(0, max - 1).join('')}…` : label;
}

type FormatterContext = { location: string };

/** Index data and the labels through `valueFormatter`; `shortenTicks` cuts long labels on the ticks only. */
function indexedCategories(labels: string[], shortenTicks: boolean) {
  return {
    data: labels.map((_, i) => i),
    valueFormatter: (value: number, context: FormatterContext) => {
      const label = labels[value] ?? '';
      return shortenTicks && context.location === 'tick' ? shortenTickLabel(label) : label;
    },
  };
}

/** A horizontal category axis (column and line X axis): auto height, labels rotated when any is longer than
 * ROTATE_TICK_LABELS_OVER_CHARS, and shortened on the ticks. */
export function xCategoryAxis(labels: string[]) {
  const rotate = labels.some((l) => charCount(l) > ROTATE_TICK_LABELS_OVER_CHARS);
  return {
    ...indexedCategories(labels, true),
    height: 'auto' as const,
    ...(rotate ? { tickLabelStyle: { angle: -45, textAnchor: 'end' as const } } : {}),
  };
}

/** A vertical category axis (horizontal bar Y axis): the band height bounds the label, so only the index data. */
export function yCategoryAxis(labels: string[]) {
  return indexedCategories(labels, false);
}

// Normalize each category bucket to 100% for standardized stacking.
function toPercent(
  series: { label: string; data: number[] }[],
): { label: string; data: number[] }[] {
  const catCount = series[0]?.data.length ?? 0;
  const totals = Array.from({ length: catCount }, (_, i) =>
    series.reduce((sum, s) => sum + (s.data[i] ?? 0), 0),
  );
  return series.map((s) => ({
    label: s.label,
    data: s.data.map((v, i) => (totals[i] === 0 ? 0 : Math.round((v / totals[i]) * 100))),
  }));
}

export default function DashboardChart({ type, data, multiSeries, stackMode, height = 240, valueLabel }: Props) {
  const t = useTranslations('DashboardView');
  const seriesLabel = valueLabel ?? t('count');
  // Multi-series path
  if (multiSeries) {
    const isEmpty = multiSeries.series.length === 0 || multiSeries.categories.length === 0;
    if (isEmpty) {
      return (
        <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <Typography variant="caption" color="textSecondary">{t('noData')}</Typography>
        </Box>
      );
    }

    // Line chart: multi-series time series (group_by_bucket + series_field)
    if (type === 'line') {
      return (
        <LineChart
          height={height}
          xAxis={[{ scaleType: 'point', ...xCategoryAxis(multiSeries.categories) }]}
          series={multiSeries.series.map((s) => ({ label: s.label, data: s.data }))}
        />
      );
    }

    const normalized = stackMode === 'standardized' ? toPercent(multiSeries.series) : multiSeries.series;
    const isStacked = stackMode === 'stacked' || stackMode === 'standardized';
    const chartSeries = normalized.map((s) => ({
      label: s.label,
      data: s.data,
      ...(isStacked ? { stack: 'total' } : {}),
    }));

    if (type === 'bar') {
      return (
        <BarChart
          height={height}
          layout="horizontal"
          yAxis={[{ scaleType: 'band', ...yCategoryAxis(multiSeries.categories) }]}
          series={chartSeries}
        />
      );
    }
    // column (vertical)
    return (
      <BarChart
        height={height}
        xAxis={[{ scaleType: 'band', ...xCategoryAxis(multiSeries.categories) }]}
        series={chartSeries}
      />
    );
  }

  // Single-series path (original behaviour)
  const singleData = data ?? [];
  if (singleData.length === 0) {
    return (
      <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography variant="caption" color="textSecondary">{t('noData')}</Typography>
      </Box>
    );
  }

  if (type === 'pie') {
    return (
      <PieChart
        height={height}
        series={[
          {
            data: singleData.map((d, i) => ({ id: i, value: d.count, label: d.label })),
            highlightScope: { fade: 'global', highlight: 'item' },
          },
        ]}
      />
    );
  }

  if (type === 'bar') {
    // Horizontal bar chart
    return (
      <BarChart
        height={height}
        layout="horizontal"
        yAxis={[{ scaleType: 'band', ...yCategoryAxis(singleData.map((d) => d.label)) }]}
        series={[{ data: singleData.map((d) => d.count) }]}
      />
    );
  }

  if (type === 'line') {
    // Single-series time series (group_by_bucket without series_field)
    return (
      <LineChart
        height={height}
        xAxis={[{ scaleType: 'point', ...xCategoryAxis(singleData.map((d) => d.label)) }]}
        series={[{ label: seriesLabel, data: singleData.map((d) => d.count) }]}
      />
    );
  }

  // column (vertical bar) — default
  return (
    <BarChart
      height={height}
      xAxis={[{ scaleType: 'band', ...xCategoryAxis(singleData.map((d) => d.label)) }]}
      series={[{ data: singleData.map((d) => d.count) }]}
    />
  );
}
