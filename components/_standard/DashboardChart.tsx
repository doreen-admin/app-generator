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
};

// bar / column multi-series with stack_mode
type MultiSeriesBarColumnProps = {
  type: 'column' | 'bar';
  data?: undefined;
  multiSeries: MultiSeriesData;
  stackMode: StackMode;
  height?: number;
};

// line chart multi-series (time series from group_by_bucket + series_field)
type MultiSeriesLineProps = {
  type: 'line';
  data?: undefined;
  multiSeries: MultiSeriesData;
  stackMode?: undefined;
  height?: number;
};

type Props = SingleSeriesProps | MultiSeriesBarColumnProps | MultiSeriesLineProps;

// Category axes (Issue #1462). The axis data are the category indices, and `valueFormatter` shows the label. MUI X
// Charts' band scale drops a value it already has, so two categories with the same label would become one band, with
// the bars drawn on top of each other and the tooltip reading another category's numbers. Indices are always unique.
function indexedCategories(labels: string[]) {
  return {
    data: labels.map((_, i) => i),
    valueFormatter: (value: number) => labels[value] ?? '',
  };
}

/** A horizontal category axis (column and line X axis). */
export function xCategoryAxis(labels: string[]) {
  return indexedCategories(labels);
}

/** A vertical category axis (horizontal bar Y axis). */
export function yCategoryAxis(labels: string[]) {
  return indexedCategories(labels);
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

export default function DashboardChart({ type, data, multiSeries, stackMode, height = 240 }: Props) {
  const t = useTranslations('DashboardView');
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
        series={[{ label: t('count'), data: singleData.map((d) => d.count) }]}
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
