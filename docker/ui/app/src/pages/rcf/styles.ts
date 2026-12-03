/**
 * Centralised style objects + builders for the production RCF page. Themed off
 * the app blue (`GLASS.accent`). Presentational components import these instead
 * of inlining the repeated token blocks; one-off structural layout stays inline
 * in the components.
 */

import type { CSSProperties } from 'react';
import { GLASS, hexToRgba } from '../../components/glass/glass';

export const MONO = 'ui-monospace, SFMono-Regular, Menlo, monospace';
export const BLUE = GLASS.accent; // #3b82f6
export const BLUE_LIGHT = 'var(--t-accent-line)';

// ── On/off toggle switch ─────────────────────────────────────────────────────

export function toggleTrack(active: boolean, pending: boolean): CSSProperties {
  return {
    position: 'relative',
    display: 'inline-flex',
    alignItems: 'center',
    width: 38,
    height: 22,
    borderRadius: 11,
    border: `1px solid ${active ? hexToRgba(BLUE, 0.55) : 'var(--t-pressed)'}`,
    background: active ? 'linear-gradient(135deg, var(--t-accent) 0%, var(--t-accent-hover) 100%)' : 'var(--t-line-soft)',
    transition: 'background 0.2s ease, border-color 0.2s ease, opacity 0.2s',
    opacity: pending ? 0.55 : 1,
    flexShrink: 0,
    padding: 0,
    outline: 'none',
    boxShadow: active ? '0 0 8px color-mix(in srgb, var(--t-accent) 35%, transparent)' : 'none',
  };
}

export function toggleKnob(active: boolean): CSSProperties {
  return {
    position: 'absolute',
    left: active ? 18 : 2,
    width: 16,
    height: 16,
    borderRadius: '50%',
    background: '#fff',
    boxShadow: '0 1px 3px color-mix(in srgb, var(--u-shadow) 40%, transparent)',
    transition: 'left 0.2s ease',
  };
}

// ── Table primitives ─────────────────────────────────────────────────────────

export const numbersTh: CSSProperties = {
  padding: '12px 16px',
  textAlign: 'left',
  fontSize: '0.6rem',
  fontWeight: 700,
  textTransform: 'uppercase',
  letterSpacing: '0.12em',
  whiteSpace: 'nowrap',
  background: 'color-mix(in srgb, var(--t-accent) 4%, transparent)',
  borderBottom: '1px solid color-mix(in srgb, var(--t-accent) 10%, transparent)',
};

export const didTh: CSSProperties = {
  padding: '11px 16px',
  textAlign: 'left',
  fontSize: '0.6rem',
  fontWeight: 700,
  color: GLASS.textFaint,
  textTransform: 'uppercase',
  letterSpacing: '0.11em',
  whiteSpace: 'nowrap',
  background: 'color-mix(in srgb, var(--t-accent) 4%, transparent)',
  borderBottom: '1px solid color-mix(in srgb, var(--t-accent) 10%, transparent)',
};

export const activityTh: CSSProperties = {
  padding: '11px 14px',
  textAlign: 'left',
  fontSize: '0.6rem',
  fontWeight: 700,
  color: GLASS.textFaint,
  textTransform: 'uppercase',
  letterSpacing: '0.11em',
  whiteSpace: 'nowrap',
};

// ── Pills / badges ───────────────────────────────────────────────────────────

export function countPill(active = false): CSSProperties {
  return {
    fontSize: '0.72rem',
    fontWeight: 600,
    color: active ? BLUE_LIGHT : BLUE,
    background: 'color-mix(in srgb, var(--t-accent) 10%, transparent)',
    border: '1px solid color-mix(in srgb, var(--t-accent) 20%, transparent)',
    borderRadius: 20,
    padding: '5px 13px',
    whiteSpace: 'nowrap',
    flexShrink: 0,
    letterSpacing: '0.02em',
  };
}

// ── Modal shell ──────────────────────────────────────────────────────────────

export function modalOverlay(strong = false): CSSProperties {
  return {
    position: 'fixed',
    inset: 0,
    zIndex: 1000,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    padding: 24,
    background: strong ? 'var(--t-scrim)' : 'var(--t-scrim)',
    backdropFilter: `blur(${strong ? 5 : 4}px)`,
    WebkitBackdropFilter: `blur(${strong ? 5 : 4}px)`,
    animation: 'glass-rise 0.18s ease',
  };
}
