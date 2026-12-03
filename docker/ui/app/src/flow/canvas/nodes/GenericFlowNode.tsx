/**
 * Generic placeholder custom node (P0). A titled dark-palette card with one
 * target handle (top) and one source handle (bottom) — just enough to prove
 * custom-node rendering and edge connection. The real telephony node palette
 * (SayNode, MenuNode with per-digit handles, DialNode, …) is P1.
 *
 * React #310: this component has no hooks, so there is nothing to order — but
 * any hooks added later MUST stay above any early return.
 */
import { memo } from 'react';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import type { RFNode } from '../../store/serialize';
import { defaultLabel } from '../../model/defaults';

/** Accent per node type so the placeholder reads like the eventual palette. */
const TYPE_ACCENT: Record<string, string> = {
  entry: 'var(--t-accent-line)',
  menu: 'var(--t-violet)',
  dial: 'var(--t-ok-solid)',
  ringGroup: 'var(--t-ok-solid)',
  schedule: 'var(--t-warn-solid)',
  condition: 'var(--t-warn-solid)',
  hangup: 'var(--t-danger-solid)',
  reject: 'var(--t-danger-solid)',
};

function GenericFlowNodeImpl({ data, type, selected }: NodeProps<RFNode>) {
  const accent = (type && TYPE_ACCENT[type]) || 'var(--t-accent)';
  const title = data.label || (type ? defaultLabel(type as never) : 'Node');

  return (
    <div
      style={{
        minWidth: 160,
        borderRadius: 12,
        background: 'linear-gradient(135deg, var(--t-surface) 0%, var(--t-surface-sunken) 100%)',
        border: `1px solid ${selected ? accent : 'var(--t-tint)'}`,
        boxShadow: selected
          ? `0 0 0 1px ${accent}, 0 6px 20px -6px color-mix(in srgb, ${accent} 40%, transparent)`
          : '0 4px 14px -6px color-mix(in srgb, var(--u-shadow) 60%, transparent)',
        color: 'var(--t-text)',
        overflow: 'hidden',
        transition: 'border-color 0.15s, box-shadow 0.15s',
      }}
    >
      <Handle
        type="target"
        position={Position.Top}
        style={{ background: accent, width: 9, height: 9, border: 'none' }}
      />

      {/* Title bar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          padding: '8px 12px',
          borderBottom: '1px solid var(--t-line)',
        }}
      >
        <span
          style={{
            width: 8,
            height: 8,
            borderRadius: '50%',
            background: accent,
            boxShadow: `0 0 6px ${accent}`,
            flexShrink: 0,
          }}
        />
        <span
          style={{
            fontSize: '0.8rem',
            fontWeight: 600,
            letterSpacing: '-0.01em',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          }}
        >
          {title}
        </span>
      </div>

      {/* Type subtitle */}
      <div style={{ padding: '6px 12px 10px', fontSize: '0.65rem', color: 'var(--t-text-dim)' }}>
        {type ?? 'node'}
      </div>

      <Handle
        type="source"
        position={Position.Bottom}
        style={{ background: accent, width: 9, height: 9, border: 'none' }}
      />
    </div>
  );
}

export const GenericFlowNode = memo(GenericFlowNodeImpl);
