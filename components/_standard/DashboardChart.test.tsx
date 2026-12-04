import React from 'react';
import { screen } from '@testing-library/react';
import { renderWithIntl as render } from '@/vitest/i18n';
import { vi, describe, it, expect } from 'vitest';
import DashboardChart from './DashboardChart';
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

  // Issue #1462 (defence in depth): MUI's band scale merges equal values, so the axis data are indices.
  describe('category axis', () => {
    const tooltip = (axis: AxisProp, i: number) => axis.valueFormatter(i, { location: 'tooltip' });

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
});
