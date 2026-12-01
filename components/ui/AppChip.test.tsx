import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import AppChip from './AppChip';

describe('AppChip', () => {
  it('shows its label and no delete icon by default', () => {
    render(<AppChip label="Status = open" data-testid="chip" />);
    expect(screen.getByTestId('chip')).toHaveTextContent('Status = open');
    expect(screen.getByTestId('chip').querySelector('.MuiChip-deleteIcon')).toBeNull();
  });

  it('calls onDelete when its delete icon is clicked', () => {
    const onDelete = vi.fn();
    render(<AppChip label="Points > 3" onDelete={onDelete} data-testid="chip" />);
    fireEvent.click(screen.getByTestId('chip').querySelector('.MuiChip-deleteIcon')!);
    expect(onDelete).toHaveBeenCalledTimes(1);
  });
});
