import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { vi, describe, it, expect } from 'vitest';
import DateTimeWrapper from './DateTimeWrapper';

// Mock MUI X pickers — testing wrapper logic, not picker internals
vi.mock('@mui/x-date-pickers/LocalizationProvider', () => ({
  LocalizationProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@mui/x-date-pickers/AdapterDayjs', () => ({
  AdapterDayjs: class {},
}));
vi.mock('@mui/x-date-pickers/DatePicker', () => ({
  DatePicker: ({ label, readOnly, slotProps }: { label: string; readOnly?: boolean; slotProps?: { textField?: { required?: boolean; error?: boolean } } }) => (
    <div
      data-testid="date-picker"
      data-readonly={readOnly ? 'true' : 'false'}
      data-views="year,month,day"
      data-required={slotProps?.textField?.required ? 'true' : 'false'}
      data-error={slotProps?.textField?.error ? 'true' : 'false'}
    >
      {label}
    </div>
  ),
}));
vi.mock('@mui/x-date-pickers/DateTimePicker', () => ({
  DateTimePicker: ({ label, readOnly, views }: { label: string; readOnly?: boolean; views?: string[] }) => (
    <div
      data-testid="date-time-picker"
      data-readonly={readOnly ? 'true' : 'false'}
      data-views={views?.join(',')}
    >
      {label}
    </div>
  ),
}));
vi.mock('@mui/x-date-pickers/TimePicker', () => ({
  TimePicker: ({ label, readOnly }: { label: string; readOnly?: boolean }) => (
    <div
      data-testid="time-picker"
      data-readonly={readOnly ? 'true' : 'false'}
    >
      {label}
    </div>
  ),
}));

describe('DateTimeWrapper', () => {
  describe('Picker selection', () => {
    it('renders DateTimePicker when show_date=true (default)', () => {
      render(<DateTimeWrapper label="Event Time" date_time={null} />);
      expect(screen.getByTestId('date-time-picker')).toBeInTheDocument();
      expect(screen.queryByTestId('time-picker')).not.toBeInTheDocument();
    });

    it('renders TimePicker when show_date=false and show_time=true', () => {
      render(<DateTimeWrapper label="Start Time" date_time={null} show_date={false} show_time={true} />);
      expect(screen.getByTestId('time-picker')).toBeInTheDocument();
      expect(screen.queryByTestId('date-time-picker')).not.toBeInTheDocument();
    });

    it('renders no picker when show_date=false and show_time=false', () => {
      render(<DateTimeWrapper label="Hidden" date_time={null} show_date={false} show_time={false} />);
      expect(screen.queryByTestId('date-time-picker')).not.toBeInTheDocument();
      expect(screen.queryByTestId('time-picker')).not.toBeInTheDocument();
    });

    it('renders DatePicker when show_date=true and show_time=false', () => {
      render(<DateTimeWrapper label="Date Only" date_time={null} show_date={true} show_time={false} />);
      expect(screen.getByTestId('date-picker')).toBeInTheDocument();
      expect(screen.queryByTestId('time-picker')).not.toBeInTheDocument();
    });
  });

  describe('Label', () => {
    it('passes label to DateTimePicker', () => {
      render(<DateTimeWrapper label="Scheduled At" date_time={null} />);
      expect(screen.getByText('Scheduled At')).toBeInTheDocument();
    });

    it('passes label to TimePicker', () => {
      render(<DateTimeWrapper label="Meeting Time" date_time={null} show_date={false} show_time={true} />);
      expect(screen.getByText('Meeting Time')).toBeInTheDocument();
    });
  });

  describe('Date value', () => {
    it('renders with a null date without error', () => {
      render(<DateTimeWrapper label="When" date_time={null} />);
      expect(screen.getByTestId('date-time-picker')).toBeInTheDocument();
    });

    it('renders with a Date value without error', () => {
      render(<DateTimeWrapper label="When" date_time={new Date('2024-06-15T09:30:00Z')} />);
      expect(screen.getByTestId('date-time-picker')).toBeInTheDocument();
    });
  });

  describe('readOnly prop', () => {
    it('passes readOnly=true to DateTimePicker', () => {
      render(<DateTimeWrapper label="Timestamp" date_time={null} readOnly={true} />);
      expect(screen.getByTestId('date-time-picker')).toHaveAttribute('data-readonly', 'true');
    });

    it('does not set readOnly on DateTimePicker by default', () => {
      render(<DateTimeWrapper label="Timestamp" date_time={null} />);
      expect(screen.getByTestId('date-time-picker')).toHaveAttribute('data-readonly', 'false');
    });

    it('passes readOnly=true to TimePicker', () => {
      render(<DateTimeWrapper label="Time" date_time={null} show_date={false} show_time={true} readOnly={true} />);
      expect(screen.getByTestId('time-picker')).toHaveAttribute('data-readonly', 'true');
    });
  });

  describe('Views configuration', () => {
    it('includes time views when show_time=true', () => {
      render(<DateTimeWrapper label="Full" date_time={null} show_date={true} show_time={true} />);
      const picker = screen.getByTestId('date-time-picker');
      expect(picker.getAttribute('data-views')).toContain('hours');
      expect(picker.getAttribute('data-views')).toContain('minutes');
    });

    it('excludes time views when show_time=false', () => {
      render(<DateTimeWrapper label="Date only" date_time={null} show_date={true} show_time={false} />);
      const picker = screen.getByTestId('date-picker');
      expect(picker.getAttribute('data-views')).not.toContain('hours');
      expect(picker.getAttribute('data-views')).not.toContain('minutes');
    });
  });

  // Issue #1487: the browser must show its validation bubble on an empty required field.
  describe('required stand-in input', () => {
    const proxy = () => screen.queryByTestId('datetime-required-proxy') as HTMLInputElement | null;

    it('is rendered for a required, editable field and is invalid while empty', () => {
      render(<DateTimeWrapper label="Due" date_time={null} show_time={false} required />);
      const input = proxy();
      expect(input).not.toBeNull();
      expect(input!.required).toBe(true);
      expect(input!.checkValidity()).toBe(false);
      expect(input!.validationMessage).not.toBe('');
    });

    it('is valid once a date is set', () => {
      render(<DateTimeWrapper label="Due" date_time={new Date('2025-01-15T00:00:00Z')} show_time={false} required />);
      expect(proxy()!.checkValidity()).toBe(true);
    });

    it('covers the input box instead of collapsing to zero height', () => {
      render(<DateTimeWrapper label="Due" date_time={null} show_time={false} required />);
      const style = proxy()!.style;
      expect(style.position).toBe('absolute');
      expect(style.top).toBe('16px');
      expect(style.bottom).toBe('8px');
      expect(style.height).not.toBe('0px');
      expect(style.opacity).toBe('0');
      expect(style.pointerEvents).toBe('none');
    });

    it('comes before the picker so the browser reports it first', () => {
      render(<DateTimeWrapper label="Due" date_time={null} show_time={false} required />);
      const picker = screen.getByTestId('date-picker');
      expect(proxy()!.compareDocumentPosition(picker) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });

    it('is not rendered for an optional or read-only field', () => {
      const { unmount } = render(<DateTimeWrapper label="Due" date_time={null} show_time={false} />);
      expect(proxy()).toBeNull();
      unmount();
      render(<DateTimeWrapper label="Due" date_time={null} show_time={false} required readOnly />);
      expect(proxy()).toBeNull();
    });

    it('marks the picker as errored when the browser reports the field invalid', () => {
      const { rerender } = render(<DateTimeWrapper label="Due" date_time={null} show_time={false} required />);
      const picker = screen.getByTestId('date-picker');
      expect(picker).toHaveAttribute('data-required', 'true');
      expect(picker).toHaveAttribute('data-error', 'false');
      fireEvent.invalid(proxy()!);
      expect(screen.getByTestId('date-picker')).toHaveAttribute('data-error', 'true');
      rerender(<DateTimeWrapper label="Due" date_time={new Date('2025-01-15T00:00:00Z')} show_time={false} required />);
      expect(screen.getByTestId('date-picker')).toHaveAttribute('data-error', 'false');
    });

    it('blocks the submit of its form while empty', () => {
      render(
        <form>
          <DateTimeWrapper label="Due" date_time={null} show_time={false} required />
        </form>,
      );
      const form = proxy()!.form!;
      expect(form.checkValidity()).toBe(false);
    });
  });
});
