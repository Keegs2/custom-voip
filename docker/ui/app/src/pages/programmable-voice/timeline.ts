/**
 * The call timeline: the call's events (contract K3) and its callback
 * deliveries (K7), merged into one list of plain-worded steps, oldest first.
 * Pure: no React, no requests.
 */
import type { StatusTone } from '../../styles/theme';
import type { JsonObject, JsonValue, PvCall, PvCallEvent, PvDelivery } from '../../types/pv';
import { duration, hostOf, phone } from './format';
import {
  callStatusWords,
  deliveryKindLabel,
  deliveryStatusWords,
  endedByWords,
  failureReasonWords,
  fetchPurposeWords,
  hangupCauseWords,
  refusedWords,
  verbWords,
} from './labels';

/** Who the step belongs to. Shown as a word, never as colour alone. */
export type TimelineLane = 'call' | 'server' | 'instruction' | 'callback' | 'recording' | 'platform';

export const LANE_LABEL: Record<TimelineLane, string> = {
  call: 'Call',
  server: 'Your server',
  instruction: 'Instruction',
  callback: 'Callback',
  recording: 'Recording',
  platform: 'Platform',
};

export interface TimelineChip {
  text: string;
  tone: StatusTone;
}

export interface TimelineFact {
  label: string;
  value: string;
}

export interface TimelineEntry {
  key: string;
  at: string;
  lane: TimelineLane;
  tone: StatusTone;
  /** The step in plain words. */
  title: string;
  /** A URL or other exact value shown under the title in monospace. */
  subject: string | null;
  /** Why it matters or what to do, when the step went wrong. */
  note: string | null;
  chips: TimelineChip[];
  /** Protocol detail, shown on request. */
  facts: TimelineFact[];
  /** The event as the API recorded it, shown on request. */
  raw: { type: string; detail: JsonObject } | null;
  /** Set on a callback step: opens the delivery. */
  delivery: PvDelivery | null;
}

/* ─── Reading an event's detail ────────────────────────────────────────── */

function str(value: JsonValue | undefined): string | null {
  if (typeof value === 'string') return value === '' ? null : value;
  if (typeof value === 'number') return String(value);
  return null;
}

function num(value: JsonValue | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function isObject(value: JsonValue | undefined): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function show(value: JsonValue): string {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

function fact(label: string, value: string | null): TimelineFact[] {
  return value === null ? [] : [{ label, value }];
}

function isSuccess(statusCode: number | null): boolean {
  return statusCode !== null && statusCode >= 200 && statusCode < 300;
}

/* ─── One event → one step ─────────────────────────────────────────────── */

type Step = Omit<TimelineEntry, 'key' | 'at' | 'raw' | 'delivery'>;

function initiatedStep(detail: JsonObject): Step {
  const direction = str(detail.direction);
  const from = str(detail.from);
  const to = str(detail.to);
  let title = 'The call started';
  if (direction === 'inbound' && from !== null) title = `A call from ${phone(from)} arrived`;
  else if (direction === 'outbound-dial' && to !== null) title = `This leg was dialled to ${phone(to)}`;
  else if (to !== null) title = `The call to ${phone(to)} started`;
  return {
    lane: 'call',
    tone: 'info',
    title,
    subject: null,
    note: null,
    chips: [],
    facts: [
      ...fact('Direction', direction),
      ...fact('From', from),
      ...fact('To', to),
      ...fact('Number', str(detail.number_did)),
      ...fact('Parent call', str(detail.parent_call_sid)),
      ...fact('Voice URL', str(detail.voice_url)),
    ],
  };
}

function completedStep(detail: JsonObject): Step {
  const status = str(detail.status) ?? 'completed';
  const words = callStatusWords(status);
  const cause = str(detail.hangup_cause);
  const sipCode = num(detail.sip_code);
  const seconds = num(detail.duration_seconds);
  const endedBy = str(detail.ended_by);
  const failure = str(detail.failure_reason);
  const reason = endedByWords(endedBy) ?? hangupCauseWords(cause);
  let note: string | null = null;
  if (failure !== null) note = failureReasonWords(failure);
  else if (status !== 'completed' && reason !== null) note = `${reason}.`;
  return {
    lane: 'call',
    tone: words.tone,
    title: status === 'completed' ? `The call ended${reason === null ? '' : `: ${reason.toLowerCase()}`}` : words.meaning,
    subject: null,
    note,
    chips: [
      { text: words.label, tone: words.tone },
      ...(seconds !== null && seconds > 0 ? [{ text: duration(seconds), tone: 'neutral' as const }] : []),
    ],
    facts: [
      ...fact('Status', status),
      ...fact('Failure reason', failure),
      ...fact('Hang-up cause', cause),
      ...fact('SIP code', sipCode === null ? null : String(sipCode)),
      ...fact('Duration', seconds === null ? null : `${seconds} s`),
      ...fact('Billable seconds', str(detail.billsec)),
      ...fact('Ended by', endedBy),
    ],
  };
}

function fetchStep(detail: JsonObject): Step {
  const purpose = str(detail.purpose);
  const method = str(detail.method);
  const url = str(detail.url);
  const statusCode = num(detail.status_code);
  const latency = num(detail.latency_ms);
  const attempt = num(detail.attempt);
  const error = str(detail.error);
  const signed = detail.signed === true;
  const failed = error !== null || !isSuccess(statusCode);

  const chips: TimelineChip[] = [];
  if (statusCode !== null) chips.push({ text: String(statusCode), tone: isSuccess(statusCode) ? 'ok' : 'danger' });
  else if (error !== null) chips.push({ text: 'No answer', tone: 'danger' });
  if (latency !== null) chips.push({ text: `${latency} ms`, tone: 'neutral' });
  chips.push(signed ? { text: 'Signed', tone: 'ok' } : { text: 'Not signed', tone: 'warn' });
  if (attempt !== null && attempt > 1) chips.push({ text: `Attempt ${attempt}`, tone: 'warn' });

  const notes: string[] = [];
  if (error !== null) notes.push(`The request failed: ${error}.`);
  else if (statusCode !== null && !isSuccess(statusCode)) {
    notes.push(`Your server answered ${statusCode}. Only a 2xx answer is used as instructions.`);
  }
  if (!signed) notes.push('This request was not signed because the account has no signing secret.');

  return {
    lane: 'server',
    tone: failed ? 'danger' : 'neutral',
    title: fetchPurposeWords(purpose),
    subject: url === null ? null : `${method ?? 'POST'} ${url}`,
    note: notes.length > 0 ? notes.join(' ') : null,
    chips,
    facts: [
      ...fact('Purpose', purpose),
      ...fact('Method', method),
      ...fact('URL', url),
      ...fact('Attempt', attempt === null ? null : String(attempt)),
      ...fact('Signed', signed ? 'Yes' : 'No'),
      ...fact('Status code', statusCode === null ? null : String(statusCode)),
      ...fact('Latency', latency === null ? null : `${latency} ms`),
      ...fact('Answer size', num(detail.bytes) === null ? null : `${num(detail.bytes)} bytes`),
      ...fact('Error', error),
    ],
  };
}

function verbStep(detail: JsonObject): Step {
  const name = str(detail.name) ?? 'Instruction';
  const attrs = isObject(detail.attrs) ? detail.attrs : {};
  return {
    lane: 'instruction',
    tone: 'neutral',
    title: verbWords(name),
    subject: null,
    note: null,
    chips: [{ text: `<${name}>`, tone: 'info' }],
    facts: [
      ...fact('Position in the document', num(detail.index) === null ? null : String(num(detail.index))),
      ...Object.entries(attrs).map(([label, value]) => ({ label, value: show(value) })),
    ],
  };
}

function recordingStep(detail: JsonObject): Step {
  const seconds = num(detail.seconds);
  const channels = num(detail.channels);
  return {
    lane: 'recording',
    tone: 'ok',
    title: 'A recording was saved',
    subject: null,
    note: null,
    chips: [
      ...(seconds === null ? [] : [{ text: duration(seconds), tone: 'neutral' as const }]),
      ...(channels === null ? [] : [{ text: channels === 1 ? '1 channel' : `${channels} channels`, tone: 'neutral' as const }]),
    ],
    facts: [...fact('Recording', str(detail.recording_uuid)), ...fact('Made by', str(detail.source))],
  };
}

function refusedStep(detail: JsonObject): Step {
  const what = str(detail.what);
  const message = str(detail.message);
  return {
    lane: 'platform',
    tone: 'danger',
    title: refusedWords(what),
    subject: null,
    note: message,
    chips: [{ text: 'Refused', tone: 'danger' }],
    facts: [...fact('What', what), ...fact('Code', str(detail.code)), ...fact('Message', message)],
  };
}

/** An action taken on the live call through the API or this page. */
function commandStep(detail: JsonObject): Step {
  const action = str(detail.action);
  const url = str(detail.url);
  const digits = str(detail.digits);
  let title = 'A command was sent to the call';
  if (action === 'hangup') title = 'A hang-up was requested through the API';
  else if (action === 'redirect') title = 'The call was sent to new instructions through the API';
  else if (action === 'send_digits') title = `Keys were pressed on the call through the API${digits === null ? '' : `: ${digits}`}`;
  return {
    lane: 'platform',
    tone: 'info',
    title,
    subject: url === null ? null : `${str(detail.method) ?? 'POST'} ${url}`,
    note: null,
    chips: [],
    facts: [...fact('Action', action), ...fact('URL', url), ...fact('Method', str(detail.method)), ...fact('Digits', digits)],
  };
}

function plainStep(lane: TimelineLane, tone: StatusTone, title: string, note: string | null = null): Step {
  return { lane, tone, title, subject: null, note, chips: [], facts: [] };
}

function stepOf(event: PvCallEvent): Step {
  switch (event.type) {
    case 'call.initiated':
      return initiatedStep(event.detail);
    case 'call.queued':
      return plainStep('platform', 'info', 'The API accepted the call and queued it to be placed');
    case 'call.ringing':
      return plainStep('call', 'info', 'The phone is ringing');
    case 'call.answered':
      return plainStep('call', 'ok', 'The call was answered');
    case 'command':
      return commandStep(event.detail);
    case 'unrated':
      return plainStep(
        'platform',
        'warn',
        'The call could not be priced',
        'There is no rate for this destination, so nothing was charged for it. The platform team is told about unpriced calls.',
      );
    case 'call.completed':
      return completedStep(event.detail);
    case 'fetch':
      return fetchStep(event.detail);
    case 'verb':
      return verbStep(event.detail);
    case 'recording':
      return recordingStep(event.detail);
    case 'refused':
      return refusedStep(event.detail);
    default:
      return plainStep('platform', 'neutral', `Event “${event.type}”`);
  }
}

/* ─── A delivery → one step ────────────────────────────────────────────── */

function deliveryStep(delivery: PvDelivery): TimelineEntry {
  const words = deliveryStatusWords(delivery.status);
  const chips: TimelineChip[] = [{ text: words.label, tone: words.tone }];
  if (delivery.lastStatusCode !== null) {
    chips.push({ text: String(delivery.lastStatusCode), tone: isSuccess(delivery.lastStatusCode) ? 'ok' : 'danger' });
  }
  if (delivery.lastLatencyMs !== null) chips.push({ text: `${delivery.lastLatencyMs} ms`, tone: 'neutral' });
  if (delivery.attempts > 1) chips.push({ text: `${delivery.attempts} attempts`, tone: 'warn' });

  const last =
    delivery.lastError ?? (delivery.lastStatusCode === null ? null : `your server answered ${delivery.lastStatusCode}`);
  let note: string | null = null;
  if (delivery.status === 'failed') {
    note = `Not delivered after ${delivery.attempts} ${delivery.attempts === 1 ? 'attempt' : 'attempts'}${
      last === null ? '' : `; last time ${last}`
    }. Open it to see what was sent, and replay it once your server is fixed.`;
  } else if (delivery.status === 'pending' && delivery.attempts > 0) {
    note = `Not accepted yet${last === null ? '' : ` (${last})`}. The platform keeps trying for about a day.`;
  }

  return {
    key: `delivery-${delivery.id}`,
    at: delivery.createdAt ?? '',
    lane: 'callback',
    tone: words.tone === 'ok' ? 'neutral' : words.tone,
    title: `${deliveryKindLabel(delivery.kind, delivery.event)} sent to ${hostOf(delivery.url)}`,
    subject: delivery.url,
    note,
    chips,
    facts: [],
    raw: null,
    delivery,
  };
}

/* ─── The merged timeline ──────────────────────────────────────────────── */

/**
 * `deliveries` is null when they could not be read. When they are known,
 * each is a step of its own and the API's bare `callback` events (the same
 * facts without the result) are left out.
 */
export function buildTimeline(events: PvCallEvent[], deliveries: PvDelivery[] | null): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  /** The latest unfinished instruction at each position in the document. */
  const openVerbs = new Map<number, TimelineEntry>();

  for (const event of [...events].sort((a, b) => a.seq - b.seq)) {
    if (event.type === 'callback' && deliveries !== null) continue;

    if (event.type === 'verb.done') {
      const index = num(event.detail.index);
      const started = index === null ? undefined : openVerbs.get(index);
      const result = event.detail.result;
      if (started !== undefined && index !== null) {
        openVerbs.delete(index);
        if (result !== undefined && result !== null) {
          started.facts.push({ label: 'Result', value: show(result) });
          if (typeof result === 'string' && result.length <= 24) started.chips.push({ text: result, tone: 'neutral' });
        }
        started.facts.push({ label: 'Finished', value: event.at });
        continue;
      }
    }

    const entry: TimelineEntry = {
      ...stepOf(event),
      key: event.eventId,
      at: event.at,
      raw: { type: event.type, detail: event.detail },
      delivery: null,
    };
    if (event.type === 'verb') {
      const index = num(event.detail.index);
      if (index !== null) openVerbs.set(index, entry);
    }
    entries.push(entry);
  }

  for (const delivery of deliveries ?? []) entries.push(deliveryStep(delivery));

  // Events keep the API's order; a delivery goes in by the time it was queued.
  return entries
    .map((entry, position) => ({ entry, position }))
    .sort((a, b) => {
      const byTime = Date.parse(a.entry.at) - Date.parse(b.entry.at);
      return Number.isNaN(byTime) || byTime === 0 ? a.position - b.position : byTime;
    })
    .map(({ entry }) => entry);
}

/** How many of the timeline's steps went wrong, for the summary line. */
export function countProblems(entries: TimelineEntry[]): number {
  return entries.filter((entry) => entry.tone === 'danger').length;
}

/** What is being waited for, while the call is live; null when it is over. */
export function waitingFor(call: PvCall, entries: TimelineEntry[]): string | null {
  switch (call.status) {
    case 'queued':
      return 'Placing the call…';
    case 'initiated':
      return 'Waiting for the phone to ring…';
    case 'ringing':
      return 'Ringing. Waiting for an answer…';
    case 'in-progress':
      return entries.at(-1)?.lane === 'server' ? 'Waiting for the next step…' : 'The call is under way…';
    default:
      return null;
  }
}
