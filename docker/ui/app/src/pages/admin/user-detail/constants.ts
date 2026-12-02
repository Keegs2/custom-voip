/**
 * Static config maps for the User Detail page — presence, call results, roles,
 * account types and the deterministic avatar palette. These are pure data
 * (no JSX), so they live in a plain `.ts` module away from the components.
 */

import type { AccountType, CallResult, PresenceStatus, UserRole } from './types';

export const PRESENCE_CONFIG: Record<PresenceStatus, { label: string; color: string }> = {
  available: { label: 'Available',      color: 'var(--t-ok-fg)' },
  away:      { label: 'Away',           color: 'var(--t-warn-fg)' },
  busy:      { label: 'Busy',           color: 'var(--t-danger-fg)' },
  dnd:       { label: 'Do Not Disturb', color: 'var(--t-danger-fg)' },
  offline:   { label: 'Offline',        color: 'var(--t-text-dim)' },
};

export const CALL_RESULT_COLOR: Record<CallResult, string> = {
  answered:    'var(--t-ok-solid)',
  failed:      'var(--t-danger-solid)',
  busy:        'var(--t-warn-solid)',
  'no-answer': 'var(--t-text-faint)',
  cancelled:   'var(--t-text-faint)',
};

export const ROLE_CONFIG: Record<UserRole, { label: string; color: string }> = {
  admin:    { label: 'Admin',     color: 'var(--t-violet)' },
  user:     { label: 'User',      color: 'var(--t-accent-text)' },
  readonly: { label: 'Read-Only', color: 'var(--t-text-dim)' },
};

export const ACCOUNT_TYPE_CONFIG: Record<AccountType, { label: string; color: string }> = {
  RCF:    { label: 'RCF',    color: 'var(--t-ok-fg)' },
  API:    { label: 'API',    color: 'var(--t-violet)' },
  Trunk:  { label: 'Trunk',  color: 'var(--t-warn-fg)' },
  UCaaS:  { label: 'UCaaS',  color: 'var(--t-accent-text)' },
  Hybrid: { label: 'Hybrid', color: 'var(--t-accent-text)' },
};

export const AVATAR_COLORS = [
  'var(--t-accent)', 'var(--t-violet)', 'var(--t-accent-line)', '#10b981',
  'var(--t-warn-solid)', 'var(--t-danger-solid)', '#ec4899', '#6366f1',
];
