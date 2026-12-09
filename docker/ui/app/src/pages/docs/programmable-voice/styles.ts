/**
 * Styles of the Programmable Voice documentation pages that the shared docs
 * styles (`../styles.ts`) do not already have. Theme tokens only.
 */

import type { CSSProperties } from 'react';
import { DOCS, MONO } from '../styles';
import { hexToRgba } from '../../../components/glass/glass';

export const subNav: CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 6,
  margin: '0 0 20px',
  padding: 6,
  borderRadius: 12,
  background: DOCS.scrim,
  border: '1px solid var(--t-line)',
};

export function subNavLink(active: boolean, accent: string): CSSProperties {
  return {
    padding: '7px 13px',
    borderRadius: 8,
    fontSize: '0.82rem',
    fontWeight: 600,
    textDecoration: 'none',
    color: active ? DOCS.text : DOCS.textMuted,
    background: active ? hexToRgba(accent, 0.14) : 'transparent',
    border: `1px solid ${active ? hexToRgba(accent, 0.34) : 'transparent'}`,
  };
}

export const sectionTitle: CSSProperties = {
  margin: '0 0 12px',
  fontSize: '1.08rem',
  fontWeight: 700,
  color: DOCS.text,
  letterSpacing: '-0.005em',
  scrollMarginTop: 16,
};

export const subTitle: CSSProperties = {
  margin: '26px 0 8px',
  fontSize: '0.92rem',
  fontWeight: 700,
  color: DOCS.text,
  scrollMarginTop: 16,
};

export const list: CSSProperties = {
  margin: '0 0 14px',
  paddingLeft: 20,
  fontSize: '0.9rem',
  color: DOCS.textMuted,
  lineHeight: 1.75,
};

export const tableScroll: CSSProperties = {
  overflowX: 'auto',
  borderRadius: 12,
  border: `1px solid ${hexToRgba(DOCS.accent, 0.18)}`,
  marginBottom: 20,
};

export const cellCode: CSSProperties = {
  fontFamily: MONO,
  fontSize: '0.78rem',
  fontWeight: 600,
  color: DOCS.code.keyName,
  overflowWrap: 'anywhere',
};

export const tabList: CSSProperties = {
  display: 'flex',
  gap: 4,
  marginBottom: 8,
};

export function tabButton(active: boolean, accent: string): CSSProperties {
  return {
    padding: '5px 12px',
    borderRadius: 7,
    fontSize: '0.76rem',
    fontWeight: 700,
    cursor: 'pointer',
    color: active ? DOCS.text : DOCS.textMuted,
    background: active ? hexToRgba(accent, 0.14) : 'transparent',
    border: `1px solid ${active ? hexToRgba(accent, 0.34) : 'var(--t-line)'}`,
  };
}

export function notice(tone: string): CSSProperties {
  return {
    padding: '14px 18px',
    borderRadius: 12,
    background: hexToRgba(tone, 0.08),
    border: `1px solid ${hexToRgba(tone, 0.4)}`,
    marginBottom: 16,
    fontSize: '0.88rem',
    color: DOCS.text,
    lineHeight: 1.7,
  };
}

export const link: CSSProperties = {
  color: 'var(--t-accent-text)',
  textDecoration: 'underline',
  textUnderlineOffset: 2,
};

export function errorRow(targeted: boolean): CSSProperties {
  return {
    padding: '14px 16px',
    borderRadius: 10,
    border: `1px solid ${targeted ? 'var(--t-accent-border)' : 'var(--t-line-soft)'}`,
    background: targeted ? hexToRgba(DOCS.accent, 0.08) : 'transparent',
    marginBottom: 8,
    scrollMarginTop: 16,
  };
}

export const statusPill: CSSProperties = {
  display: 'inline-block',
  padding: '1px 7px',
  borderRadius: 5,
  fontFamily: MONO,
  fontSize: '0.72rem',
  fontWeight: 700,
  background: 'var(--t-neutral-bg)',
  color: DOCS.textMuted,
};
