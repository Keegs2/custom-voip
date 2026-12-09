import type { PresenceStatus } from '../../types/softphone';
import { PRESENCE_LABEL } from './hubData';

interface PresenceIndicatorProps {
  status: PresenceStatus;
  size?: number;
  /** Show tooltip on hover */
  showLabel?: boolean;
}

/** The presence dot. Colours come from `.sp-presence` (styles/softphone.css). */
export function PresenceIndicator({ status, size = 8, showLabel = false }: PresenceIndicatorProps) {
  const label = PRESENCE_LABEL[status];
  return (
    <span
      role="img"
      title={showLabel ? label : undefined}
      aria-label={`Presence: ${label}`}
      className="sp-presence"
      data-status={status}
      style={{ width: size, height: size }}
    />
  );
}
