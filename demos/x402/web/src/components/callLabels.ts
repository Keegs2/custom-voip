import type { CallMode, CallRecord } from '../api/types';
import type { Tone } from './ui';

export const MODE_LABEL: Record<CallMode, string> = {
  capped: 'Capped call',
  open: 'Open-ended call',
};

export const MODE_SHORT: Record<CallMode, string> = {
  capped: 'Capped',
  open: 'Open-ended',
};

export interface BadgeLabel {
  tone: Tone;
  label: string;
}

export function callStateBadge(call: CallRecord): BadgeLabel {
  if (call.state === 'ringing') return { tone: 'info', label: 'Ringing' };
  if (call.state === 'active') return { tone: 'ok', label: 'In progress' };
  return call.answered_at === null ? { tone: 'warn', label: 'Not answered' } : { tone: 'neutral', label: 'Ended' };
}

export function settlementBadge(call: CallRecord): BadgeLabel {
  switch (call.settlement.status) {
    case 'settled':
      return { tone: 'ok', label: 'Settled' };
    case 'pending':
      return { tone: 'warn', label: 'To be billed' };
    case 'failed':
      return { tone: 'danger', label: 'Failed' };
    case 'not_required':
      return { tone: 'neutral', label: 'Nothing to pay' };
    case 'none':
      return { tone: 'neutral', label: 'Not yet' };
  }
}
