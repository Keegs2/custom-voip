import type { PresenceStatus } from '../../types/softphone';

interface PresenceIndicatorProps {
  status: PresenceStatus;
  size?: number;
  /** Show tooltip on hover */
  showLabel?: boolean;
}

const STATUS_COLORS: Record<PresenceStatus, string> = {
  available: 'var(--t-ok-solid)',
  busy:      'var(--t-danger-solid)',
  away:      'var(--t-warn-solid)',
  dnd:       'var(--t-danger-solid)',
  offline:   'var(--t-text-faint)',
};

const STATUS_LABELS: Record<PresenceStatus, string> = {
  available: 'Available',
  busy:      'Busy',
  away:      'Away',
  dnd:       'Do Not Disturb',
  offline:   'Offline',
};

export function PresenceIndicator({ status, size = 8, showLabel = false }: PresenceIndicatorProps) {
  const color = STATUS_COLORS[status];
  const label = STATUS_LABELS[status];

  return (
    <span
      title={showLabel ? label : undefined}
      aria-label={`Presence: ${label}`}
      className={status === 'available' ? 'sp-presence-available' : undefined}
      style={{
        display: 'inline-block',
        width: size,
        height: size,
        borderRadius: '50%',
        background: color,
        flexShrink: 0,
        // DND gets a pulsing ring to distinguish from busy
        boxShadow: status === 'dnd'
          ? `0 0 0 2px color-mix(in srgb, var(--t-danger-solid) 25%, transparent), 0 0 6px ${color}`
          : `0 0 4px color-mix(in srgb, ${color} 50%, transparent)`,
      }}
    />
  );
}
