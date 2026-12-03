/**
 * Glass status pills for a carrier's enabled state, role (primary / failover),
 * and the product types it serves. These wrap the canonical <GlassChip> so the
 * status semantics read as frosted-glass badges consistent with the rest of the
 * page. Each chip keeps a semantic colour (status), not the page accent.
 */

import { GlassChip } from '../../../../components/glass/GlassCard';
import { GLASS } from '../../../../components/glass/glass';

/** Product-type accent colours mirror the per-product hues used app-wide. */
const PRODUCT_COLOR: Record<string, string> = {
  rcf: GLASS.green,
  api: 'var(--t-violet)',
  trunk: 'var(--t-warn-solid)',
};

export function EnabledBadge({ enabled }: { enabled: boolean }) {
  return enabled
    ? <GlassChip label="Enabled" color={GLASS.successText} dot />
    : <GlassChip label="Disabled" color={GLASS.textMuted} />;
}

export function PrimaryBadge() {
  return <GlassChip label="Primary" color={GLASS.accentText} dot />;
}

export function FailoverBadge() {
  return <GlassChip label="Failover" color={GLASS.accentText} />;
}

export function ProductTypeBadge({ type }: { type: string }) {
  return <GlassChip label={type} color={PRODUCT_COLOR[type] ?? GLASS.textMuted} />;
}
