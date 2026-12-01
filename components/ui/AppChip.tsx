import { Chip } from '@mui/material';

type Color = 'default' | 'primary' | 'secondary' | 'error' | 'info' | 'success' | 'warning';
type Size = 'small' | 'medium';

interface AppChipProps {
  label: string;
  color?: Color;
  size?: Size;
  className?: string;
  /** Shows a delete icon on the chip; called when it is clicked (or Backspace / Delete is pressed on the chip). */
  onDelete?: () => void;
  'data-testid'?: string;
}

export default function AppChip({ label, color, size, className, onDelete, 'data-testid': testId }: AppChipProps) {
  return <Chip label={label} color={color} size={size} className={className} onDelete={onDelete} data-testid={testId} />;
}
