/**
 * Programmable Voice — the one place that turns the API's values into the
 * words a person reads. Protocol values stay visible one click away.
 */
import type { StatusTone } from '../../styles/theme';
import { PV_TERMINAL_STATUSES, type PvCall, type PvCallStatus, type PvRecording, type PvScope } from '../../types/pv';
import { duration, money } from './format';

export interface StatusWords {
  label: string;
  tone: StatusTone;
  /** What it means, for a person who does not know the term. */
  meaning: string;
}

const CALL_STATUS: Record<PvCallStatus, StatusWords> = {
  queued: { label: 'Queued', tone: 'info', meaning: 'The call is accepted and about to be placed.' },
  initiated: { label: 'Starting', tone: 'info', meaning: 'The call is being set up.' },
  ringing: { label: 'Ringing', tone: 'info', meaning: 'The phone is ringing.' },
  'in-progress': { label: 'In progress', tone: 'ok', meaning: 'The call is answered and under way.' },
  completed: { label: 'Completed', tone: 'ok', meaning: 'The call was answered and has ended.' },
  busy: { label: 'Busy', tone: 'warn', meaning: 'The line was busy.' },
  'no-answer': { label: 'No answer', tone: 'warn', meaning: 'Nobody answered before the ring time ran out.' },
  failed: { label: 'Failed', tone: 'danger', meaning: 'The call could not be completed.' },
  canceled: { label: 'Cancelled', tone: 'neutral', meaning: 'The call was ended before it was answered.' },
};

export function callStatusWords(status: string): StatusWords {
  return (
    CALL_STATUS[status as PvCallStatus] ?? { label: status === '' ? 'Unknown' : status, tone: 'neutral', meaning: '' }
  );
}

export function isTerminal(status: string): boolean {
  return (PV_TERMINAL_STATUSES as readonly string[]).includes(status);
}

/** A call's price, or why there is none yet. */
export function priceWords(call: PvCall): { text: string; known: boolean } {
  const price = money(call.price, call.priceUnit);
  if (price !== null) return { text: price, known: true };
  return { text: isTerminal(call.status) ? 'Not priced' : 'When it ends', known: false };
}

const DIRECTION: Record<string, { label: string; meaning: string }> = {
  inbound: { label: 'Incoming', meaning: 'Someone called one of your numbers.' },
  'outbound-api': { label: 'Outgoing', meaning: 'Placed through the API.' },
  'outbound-dial': { label: 'Dialled leg', meaning: 'A leg your instructions dialled from another call.' },
};

export function directionLabel(direction: string): string {
  return DIRECTION[direction]?.label ?? (direction === '' ? 'Unknown' : direction);
}

export function directionMeaning(direction: string): string {
  return DIRECTION[direction]?.meaning ?? '';
}

/** The switch's hang-up cause in plain words; null for a cause with no entry here. */
const HANGUP_CAUSE: Record<string, string> = {
  NORMAL_CLEARING: 'The call ended normally',
  NORMAL_UNSPECIFIED: 'The call ended',
  USER_BUSY: 'The line was busy',
  NO_ANSWER: 'Nobody answered',
  NO_USER_RESPONSE: 'The phone did not respond',
  ORIGINATOR_CANCEL: 'The caller hung up before the call was answered',
  CALL_REJECTED: 'The call was rejected',
  UNALLOCATED_NUMBER: 'That number is not in service',
  INVALID_NUMBER_FORMAT: 'That number is not valid',
  NO_ROUTE_DESTINATION: 'There is no route to that number',
  DESTINATION_OUT_OF_ORDER: 'The destination is out of order',
  SUBSCRIBER_ABSENT: 'The phone is switched off or out of reach',
  NORMAL_TEMPORARY_FAILURE: 'A temporary network failure',
  NETWORK_OUT_OF_ORDER: 'The network is out of order',
  SERVICE_UNAVAILABLE: 'The service was not available',
  RECOVERY_ON_TIMER_EXPIRE: 'The far end stopped responding',
  PROGRESS_TIMEOUT: 'The far end did not start ringing in time',
  ALLOTTED_TIMEOUT: 'The call reached its time limit',
  MEDIA_TIMEOUT: 'The audio stopped arriving',
  INCOMPATIBLE_DESTINATION: 'The far end could not agree on an audio format',
  MANAGER_REQUEST: 'The call was ended on request',
  SYSTEM_SHUTDOWN: 'The platform was restarting',
  LOSE_RACE: 'Another device answered the call',
};

export function hangupCauseWords(cause: string | null): string | null {
  return cause === null ? null : (HANGUP_CAUSE[cause] ?? null);
}

/** Why a call failed, from the API's short reason; any other reason is shown as the API wrote it. */
const FAILURE_REASON: Record<string, string> = {
  invalid_call: 'The call was no longer valid when the platform came to place it.',
  originate_rejected: 'The platform could not start the call.',
  originate_failed: 'The call could not be connected.',
  switch_unavailable: 'The platform could not place the call right now. Try again.',
  dispatch_lost: 'The call was accepted but never started. Try again.',
  call_failed: 'The call failed.',
  unknown: 'The call ended without a final report, so it was closed as failed.',
};

export function failureReasonWords(reason: string): string {
  return FAILURE_REASON[reason] ?? reason;
}

const ENDED_BY: Record<string, string> = {
  caller: 'The caller hung up',
  callee: 'The person who was called hung up',
  api: 'Ended through the API',
  limit: 'Ended by a limit (time or balance)',
  error: 'Ended by an error',
};

export function endedByWords(endedBy: string | null): string | null {
  return endedBy === null ? null : (ENDED_BY[endedBy] ?? null);
}

/** What each instruction does, in a sentence. Any other instruction is shown by its name alone. */
const VERB: Record<string, string> = {
  Say: 'Spoke a message',
  Play: 'Played audio',
  Gather: 'Waited for key presses',
  Dial: 'Dialled another number',
  Record: 'Recorded the call',
  Hangup: 'Hung up',
  Reject: 'Rejected the call',
  Redirect: 'Moved to another set of instructions',
  Pause: 'Paused',
  Connect: 'Connected the audio to a stream',
  Stream: 'Streamed the audio',
  Enqueue: 'Placed the caller in a queue',
  Leave: 'Left the queue',
};

export function verbWords(name: string): string {
  return VERB[name] ?? `Ran the ${name} instruction`;
}

const FETCH_PURPOSE: Record<string, string> = {
  voice: 'Asked your server what to do with the call',
  fallback: 'Asked your fallback URL what to do with the call',
  action: 'Sent the result to your server and asked what to do next',
  redirect: 'Asked your server for the instructions it was redirected to',
  wait: 'Asked your server what to play while waiting',
};

export function fetchPurposeWords(purpose: string | null): string {
  return (purpose !== null ? FETCH_PURPOSE[purpose] : undefined) ?? 'Sent a request to your server';
}

const REFUSED: Record<string, string> = {
  destination: 'The platform refused the destination',
  concurrency: 'The platform refused the call: too many calls at once',
  balance: 'The platform refused the call: the balance is too low',
  url: 'The platform refused a URL',
  limit: 'The platform refused the call: a limit was reached',
};

export function refusedWords(what: string | null): string {
  return (what !== null ? REFUSED[what] : undefined) ?? 'The platform refused a step';
}

const DELIVERY_STATUS: Record<string, { label: string; tone: StatusTone }> = {
  pending: { label: 'Pending', tone: 'warn' },
  delivered: { label: 'Delivered', tone: 'ok' },
  failed: { label: 'Failed', tone: 'danger' },
};

export function deliveryStatusWords(status: string): { label: string; tone: StatusTone } {
  return DELIVERY_STATUS[status] ?? { label: status === '' ? 'Unknown' : status, tone: 'neutral' };
}

export function deliveryKindLabel(kind: string, event: string | null): string {
  const what = kind === 'recording' ? 'Recording callback' : kind === 'status' ? 'Status callback' : 'Callback';
  return event === null ? what : `${what} “${event}”`;
}

export const SCOPE_WORDS: Record<PvScope, string> = {
  'calls:read': 'See calls and their timelines',
  'calls:write': 'Place calls and control live calls',
  'numbers:read': 'See numbers and their settings',
  'numbers:write': 'Attach, change and detach numbers',
  'recordings:read': 'See and download recordings',
  'webhooks:read': 'See webhook deliveries',
  'webhooks:write': 'Replay webhook deliveries',
  'usage:read': 'See usage and spend',
};

export const CALLBACK_EVENT_WORDS: Record<string, string> = {
  initiated: 'Started',
  ringing: 'Ringing',
  answered: 'Answered',
  completed: 'Ended',
};

/** How long a recording is, and whether its audio can still be played. */
export function recordingWords(recording: PvRecording): string {
  const length = recording.durationSeconds === null ? 'Recording' : duration(recording.durationSeconds);
  if (recording.status === 'deleted') return `${length} · deleted`;
  if (recording.status === 'unavailable') return `${length} · no audio was stored`;
  return length;
}

/** Which version of a flow a call ran: the draft (a test call from the builder) or a published version. */
export function flowVersionWords(version: number | null): string {
  if (version === null) return 'version not known';
  return version === 0 ? 'the draft (a test call)' : `version ${version}`;
}
