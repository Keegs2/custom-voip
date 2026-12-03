/** Payphone — plain-word labels for call records, actors and schemes. */
import type { StatusTone } from '../../styles/theme';
import type { CallMode, CallRecord, PayphoneActor, SimOutcome } from '../../types/payphone';

export const MODE_LABEL: Record<CallMode, string> = {
  capped: 'Capped call',
  open: 'Open-ended call',
};

export const MODE_SHORT: Record<CallMode, string> = {
  capped: 'Capped',
  open: 'Open-ended',
};

export interface ToneLabel {
  tone: StatusTone;
  label: string;
}

export function callStateLabel(call: CallRecord): ToneLabel {
  if (call.state === 'ringing') return { tone: 'info', label: 'Ringing' };
  if (call.state === 'active') return { tone: 'ok', label: 'In progress' };
  return call.answered_at === null ? { tone: 'warn', label: 'Not answered' } : { tone: 'neutral', label: 'Ended' };
}

export function settlementLabel(call: CallRecord): ToneLabel {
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

export const ACTOR_LABEL: Record<PayphoneActor, string> = {
  agent: 'Agent',
  service: 'Service',
  facilitator: 'Payment facilitator',
  chain: 'Blockchain',
  switch: 'Phone switch',
};

/** The x402 scheme names, explained; shown only as protocol detail. */
export const SCHEME_LABEL: Record<string, string> = {
  exact: 'exact (a fixed price)',
  upto: 'upto (a ceiling; the real cost is settled later)',
  'batch-settlement': 'batch-settlement (a payment channel with vouchers)',
};

export const DRIVER_LABEL: Record<string, string> = {
  simulated: 'Simulated calls',
  esl: 'Real calls through the sandbox switch',
};

export const OUTCOME_LABEL: Record<SimOutcome, string> = {
  answer: 'The call is answered',
  no_answer: 'Nobody answers',
  busy: 'The line is busy',
  failed: 'The call fails',
};
