import React from 'react';
import { screen } from '@testing-library/react';
import { renderWithIntl as render } from '@/vitest/i18n';
import { vi, describe, it, expect } from 'vitest';
import DashboardChart, { shortenTickLabel, TICK_LABEL_MAX_CHARS } from './DashboardChart';
import type { ChartDatum } from './DashboardChart';

vi.mock('@mui/x-charts/PieChart', () => ({
  PieChart: ({ series, height }: { series: unknown[]; height: number }) => (
    <div data-testid="pie-chart" data-series-count={series.length} data-height={height} />
  ),
}));

// The last props each cartesian chart was rendered with, so the axis config can be inspected.
type AxisProp = {
  scaleType: string;
  data: number[];
  valueFormatter: (value: number, context: { location: string }) => string;
  height?: number | 'auto';
  tickLabelStyle?: { angle?: number; textAnchor?: string };
};
type CartesianProps = { series: unknown[]; height: number; xAxis?: AxisProp[]; yAxis?: AxisProp[]; layout?: string };
const lastProps: { bar?: CartesianProps; line?: CartesianProps } = {};

vi.mock('@mui/x-charts/BarChart', () => ({
  BarChart: (props: CartesianProps) => {
    lastProps.bar = props;
    return <div data-testid="bar-chart" data-series-count={props.series.length} data-height={props.height} />;
  },
}));

vi.mock('@mui/x-charts/LineChart', () => ({
  LineChart: (props: CartesianProps) => {
    lastProps.line = props;
    return <div data-testid="line-chart" data-series-count={props.series.length} />;
  },
}));

const sampleData: ChartDatum[] = [
  { label: 'Alpha', count: 10 },
  { label: 'Beta', count: 20 },
];

describe('DashboardChart', () => {
  describe('empty state', () => {
    it('renders "No data" message when data array is empty (pie)', () => {
      render(<DashboardChart type="pie" data={[]} />);
      expect(screen.getByText('No data')).toBeInTheDocument();
    });

    it('renders "No data" message when data array is empty (bar)', () => {
      render(<DashboardChart type="bar" data={[]} />);
      expect(screen.getByText('No data')).toBeInTheDocument();
    });

    it('does not render any chart when data is empty', () => {
      render(<DashboardChart type="pie" data={[]} />);
      expect(screen.queryByTestId('pie-chart')).not.toBeInTheDocument();
      expect(screen.queryByTestId('bar-chart')).not.toBeInTheDocument();
    });
  });

  describe('type="pie"', () => {
    it('renders PieChart with data', () => {
      render(<DashboardChart type="pie" data={sampleData} />);
      expect(screen.getByTestId('pie-chart')).toBeInTheDocument();
    });

    it('does not render BarChart', () => {
      render(<DashboardChart type="pie" data={sampleData} />);
      expect(screen.queryByTestId('bar-chart')).not.toBeInTheDocument();
    });
  });

  describe('type="bar"', () => {
    it('renders BarChart with data', () => {
      render(<DashboardChart type="bar" data={sampleData} />);
      expect(screen.getByTestId('bar-chart')).toBeInTheDocument();
    });

    it('does not render PieChart', () => {
      render(<DashboardChart type="bar" data={sampleData} />);
      expect(screen.queryByTestId('pie-chart')).not.toBeInTheDocument();
    });
  });

  describe('height prop', () => {
    it('passes default height 240 to chart', () => {
      render(<DashboardChart type="bar" data={sampleData} />);
      expect(screen.getByTestId('bar-chart')).toHaveAttribute('data-height', '240');
    });

    it('passes custom height to chart', () => {
      render(<DashboardChart type="pie" data={sampleData} height={300} />);
      expect(screen.getByTestId('pie-chart')).toHaveAttribute('data-height', '300');
    });
  });

  // Issue #1461: a column chart's X axis showed no labels (MUI ellipsized them to '' in the default 25px axis).
  describe('category axis', () => {
    const longData: ChartDatum[] = [
      { label: 'Release 1.0 Regression', count: 32 },
      { label: 'Release 1.0 Smoke', count: 6 },
    ];
    const tick = (axis: AxisProp, i: number) => axis.valueFormatter(i, { location: 'tick' });
    const tooltip = (axis: AxisProp, i: number) => axis.valueFormatter(i, { location: 'tooltip' });

    it('column (single series): auto height, rotated, shortened ticks and full tooltip labels', () => {
      render(<DashboardChart type="column" data={longData} />);
      const [x] = lastProps.bar!.xAxis!;
      expect(x.scaleType).toBe('band');
      expect(x.height).toBe('auto');
      expect(x.tickLabelStyle).toEqual({ angle: -45, textAnchor: 'end' });
      expect(tick(x, 0)).toBe('Release 1.0 Reg…');
      expect(tick(x, 0)).toHaveLength(TICK_LABEL_MAX_CHARS);
      expect(tick(x, 1)).toBe('Release 1.0 Smoke'.slice(0, TICK_LABEL_MAX_CHARS - 1) + '…');
      expect(tooltip(x, 0)).toBe('Release 1.0 Regression');
      expect(tooltip(x, 1)).toBe('Release 1.0 Smoke');
    });

    it('column (single series): short labels get auto height but are not rotated', () => {
      render(<DashboardChart type="column" data={sampleData} />);
      const [x] = lastProps.bar!.xAxis!;
      expect(x.height).toBe('auto');
      expect(x.tickLabelStyle).toBeUndefined();
      expect(tick(x, 0)).toBe('Alpha');
    });

    it('column (stacked / grouped multi series) gets the same X axis', () => {
      for (const stackMode of ['stacked', 'grouped'] as const) {
        render(
          <DashboardChart
            type="column"
            stackMode={stackMode}
            multiSeries={{ categories: ['Release 1.0 Regression', 'Release 1.0 Smoke'], series: [{ label: 'Passed', data: [1, 2] }] }}
          />,
        );
        const [x] = lastProps.bar!.xAxis!;
        expect(x.height).toBe('auto');
        expect(x.tickLabelStyle).toEqual({ angle: -45, textAnchor: 'end' });
        expect(tooltip(x, 0)).toBe('Release 1.0 Regression');
      }
    });

    it('line: the point X axis gets the same treatment, single and multi series', () => {
      render(<DashboardChart type="line" data={[{ label: '2026-12-01 10:00', count: 1 }]} />);
      let [x] = lastProps.line!.xAxis!;
      expect(x.scaleType).toBe('point');
      expect(x.height).toBe('auto');
      expect(x.tickLabelStyle).toEqual({ angle: -45, textAnchor: 'end' });
      render(<DashboardChart type="line" multiSeries={{ categories: ['2026-12'], series: [{ label: 'A', data: [1] }] }} />);
      [x] = lastProps.line!.xAxis!;
      expect(x.height).toBe('auto');
      expect(tick(x, 0)).toBe('2026-12');
    });

    it('bar (horizontal): Y axis keeps full labels on the ticks and has no height setting', () => {
      render(<DashboardChart type="bar" data={longData} />);
      const [y] = lastProps.bar!.yAxis!;
      expect(y.height).toBeUndefined();
      expect(tick(y, 0)).toBe('Release 1.0 Regression');
    });

    // Issue #1462 (defence in depth): MUI's band scale merges equal values, so the axis data are indices.
    it('axis data are unique indices even when two categories share a label', () => {
      const dup: ChartDatum[] = [
        { label: 'Same', count: 1 },
        { label: 'Same', count: 2 },
      ];
      render(<DashboardChart type="column" data={dup} />);
      const [x] = lastProps.bar!.xAxis!;
      expect(x.data).toEqual([0, 1]);
      expect(tooltip(x, 1)).toBe('Same');
      render(<DashboardChart type="bar" data={dup} />);
      expect(lastProps.bar!.yAxis![0].data).toEqual([0, 1]);
    });
  });

  describe('shortenTickLabel', () => {
    it('keeps a label that fits and cuts a longer one with an ellipsis', () => {
      expect(shortenTickLabel('Short')).toBe('Short');
      expect(shortenTickLabel('x'.repeat(TICK_LABEL_MAX_CHARS))).toBe('x'.repeat(TICK_LABEL_MAX_CHARS));
      expect(shortenTickLabel('x'.repeat(TICK_LABEL_MAX_CHARS + 1))).toBe('x'.repeat(TICK_LABEL_MAX_CHARS - 1) + '…');
    });

    it('counts characters, not UTF-16 units (Japanese and emoji are never split)', () => {
      expect(shortenTickLabel('リリース1.0回帰テスト計画の長い名前です')).toBe('リリース1.0回帰テスト計画の…');
      expect(Array.from(shortenTickLabel('😀'.repeat(20)))).toHaveLength(TICK_LABEL_MAX_CHARS);
    });
  });
});
