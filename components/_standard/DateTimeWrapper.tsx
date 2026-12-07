'use client';
import { useState } from 'react';
import dayjs from 'dayjs';
import { DatePicker } from '@mui/x-date-pickers/DatePicker';
import { DateTimePicker } from '@mui/x-date-pickers/DateTimePicker';
import { TimePicker } from '@mui/x-date-pickers/TimePicker';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export default function DateTimeWrapper({label, date_time, show_date = true, show_time = true, readOnly = false, required = false, onChange, ...other}: {label: string, date_time: Date | null, show_date?: boolean, show_time?: boolean, readOnly?: boolean, required?: boolean, [key: string]: any}) {
    // Set when the browser refused the submit because this required field is empty, so the
    // field turns red together with the browser's validation bubble; cleared on the next change.
    const [invalid, setInvalid] = useState(false);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const handleChange = (...args: any[]) => {
      setInvalid(false);
      if (typeof onChange === 'function') onChange(...args);
    };
    const showError = required && !readOnly && invalid && !date_time;
    return (
    <div style={{ position: 'relative' }}>
      {/* A required, empty picker blocks the submit through this stand-in input (Issue #1487).
          It comes before the picker's own hidden input, so the browser reports it first and
          anchors its "Please fill out this field" bubble to it. It covers the picker's input
          box (TextField margin="normal": 16px above, 8px below), so the bubble points at the
          visible field: a zero-height box shows no bubble at all. Transparent and click-through,
          the picker underneath still receives every pointer event. */}
      {required && !readOnly && (
        <input
          tabIndex={-1}
          required
          aria-hidden="true"
          data-testid="datetime-required-proxy"
          value={date_time ? 'set' : ''}
          onChange={() => {}}
          onInvalid={() => setInvalid(true)}
          style={{ opacity: 0, position: 'absolute', top: 16, bottom: 8, left: 0, width: '100%', height: 'auto', boxSizing: 'border-box', margin: 0, padding: 0, border: 'none', pointerEvents: 'none' }}
        />
      )}
      {/* The app-wide LocalizationProvider (app/[locale]/providers.tsx) supplies the adapter and locale. */}
      <>
        { show_date && !show_time && (
        <DatePicker
          label={label}
          value={date_time ? dayjs(date_time) : null}
          {...(readOnly ? { readOnly: true } : {})}
          slotProps={{ field: { clearable: true }, textField: { margin: 'normal', required, ...(showError ? { error: true } : {}) } }}
          {...other}
          {...(onChange !== undefined ? { onChange: handleChange } : {})}
        /> )
        }
        { show_date && show_time && (
        <DateTimePicker
          views={['year', 'month', 'day', 'hours', 'minutes']}
          label={label}
          value={date_time ? dayjs(date_time) : null}
          {...(readOnly ? { readOnly: true } : {})}
          slotProps={{ field: { clearable: true }, textField: { margin: 'normal', required, ...(showError ? { error: true } : {}) } }}
          {...other}
          {...(onChange !== undefined ? { onChange: handleChange } : {})}
        /> )
        }
        { !show_date && show_time && (
        <TimePicker
          views={['hours', 'minutes']}
          label={label}
          value={date_time ? dayjs(date_time) : null}
          {...(readOnly ? { readOnly: true } : {})}
          slotProps={{ field: { clearable: true }, textField: { margin: 'normal', required, ...(showError ? { error: true } : {}) } }}
          {...other}
          {...(onChange !== undefined ? { onChange: handleChange } : {})}
        />
         )
        }
      </>
    </div>
    );
}