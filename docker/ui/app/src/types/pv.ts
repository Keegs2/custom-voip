/**
 * Programmable Voice — the resources of the public `/v2` API as the portal
 * holds them. Contract: docs/PV_FOUNDATION_CONTRACT.md (K1 identifiers, K2
 * call fields, K3 timeline events, K6 routes, K7 deliveries).
 *
 * `src/api/pv.ts` reads every response into these shapes; nothing else in
 * the app touches a raw `/v2` body.
 */
import type { PvCallFlowRef, PvFlowRef } from './pvFlow';

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

/** A cursor-paged list (`{"data": [...], "next_cursor": "<opaque>|null"}`). */
export interface PvPage<T> {
  data: T[];
  nextCursor: string | null;
}

/* ─── Account ──────────────────────────────────────────────────────────── */

export interface PvAccount {
  accountSid: string;
  name: string;
  status: string;
  limits: {
    callsPerSecond: number | null;
    callsPerMinute: number | null;
    concurrentCalls: number | null;
    maxCallSeconds: number | null;
  };
  pricing: {
    /** Decimal string, as the API sends it. */
    perCallFee: string | null;
    currency: string | null;
  };
  /** What the account can spend (balance plus credit limit), as a decimal string; null when the API did not say. */
  balance: { available: string; currency: string | null } | null;
  /** Null when the API did not say. */
  internationalCalling: boolean | null;
  /** A hosted instruction document that says a sentence and hangs up, for a first call. */
  helloUrl: string | null;
}

/* ─── Calls ────────────────────────────────────────────────────────────── */

export const PV_CALL_STATUSES = [
  'queued',
  'initiated',
  'ringing',
  'in-progress',
  'completed',
  'busy',
  'no-answer',
  'failed',
  'canceled',
] as const;
export type PvCallStatus = (typeof PV_CALL_STATUSES)[number];

/** A call in one of these states never changes again. */
export const PV_TERMINAL_STATUSES: readonly PvCallStatus[] = ['completed', 'busy', 'no-answer', 'failed', 'canceled'];

export const PV_DIRECTIONS = ['inbound', 'outbound-api', 'outbound-dial'] as const;
export type PvDirection = (typeof PV_DIRECTIONS)[number];

export const PV_CALLBACK_EVENTS = ['initiated', 'ringing', 'answered', 'completed'] as const;
export type PvCallbackEvent = (typeof PV_CALLBACK_EVENTS)[number];

export type PvHttpMethod = 'GET' | 'POST';

/** Audio quality of one direction of a call. */
export interface PvQualityDirection {
  /** The direction as the API names it. */
  name: string;
  mos: number | null;
  lossPercent: number | null;
  jitterMs: number | null;
}

export interface PvCall {
  callSid: string;
  parentCallSid: string | null;
  /** The API's value; one of `PV_DIRECTIONS` unless the API adds another. */
  direction: string;
  from: string;
  to: string;
  /** The API's value; one of `PV_CALL_STATUSES` unless the API adds another. */
  status: string;
  numberDid: string | null;
  voiceUrl: string | null;
  voiceMethod: string | null;
  fallbackUrl: string | null;
  statusCallback: string | null;
  statusCallbackEvents: string[];
  ringTimeoutSeconds: number | null;
  maxDurationSeconds: number | null;
  queuedAt: string | null;
  startedAt: string | null;
  answeredAt: string | null;
  endedAt: string | null;
  durationSeconds: number | null;
  hangupCause: string | null;
  sipCode: number | null;
  failureReason: string | null;
  /** Decimal string, as the API sends it; null until the call is priced. */
  price: string | null;
  priceUnit: string | null;
  billedSeconds: number | null;
  ratedAt: string | null;
  createdAt: string | null;
  quality: PvQualityDirection[] | null;
  /** Call SIDs of the legs this call dialled. */
  legs: string[];
  /** The flow the call ran (docs/PV_FLOWS_CONTRACT.md F3); null for a call that follows a server. */
  flow: PvCallFlowRef | null;
}

export interface PvCallFilters {
  status?: string;
  direction?: string;
  from?: string;
  to?: string;
  number?: string;
  parentCallSid?: string;
  startedAfter?: string;
  startedBefore?: string;
}

/** A call follows a server's instructions (`url`) or a flow (`flow_id`), never both. */
export type PvCallCreate = { from: string; to: string } & (
  | { url: string; method?: PvHttpMethod }
  /** `flow_draft: true` runs the flow's draft (the builder's test call); without it the live version runs. */
  | { flow_id: string; flow_draft?: true }
);

export type PvCallAction =
  | { action: 'hangup' }
  | { action: 'redirect'; url: string; method?: PvHttpMethod }
  | { action: 'send_digits'; digits: string };

/** One fact on a call's timeline (K3, plus the API's own event types). */
export interface PvCallEvent {
  eventId: string;
  at: string;
  seq: number;
  type: string;
  detail: JsonObject;
}

/* ─── Numbers ──────────────────────────────────────────────────────────── */

export interface PvNumber {
  did: string;
  enabled: boolean;
  voiceUrl: string | null;
  voiceMethod: string | null;
  fallbackUrl: string | null;
  statusCallback: string | null;
  statusCallbackEvents: string[];
  createdAt: string | null;
  /** The flow that answers the number; while one is attached `voiceUrl` is null. */
  flow: PvFlowRef | null;
}

/** A number assigned to the account that is not attached yet. */
export interface PvAttachableNumber {
  did: string;
  /** Where the number is (city, state), or the number itself. */
  label: string;
}

/** The fields a number can be attached or changed with. */
export interface PvNumberCommonWrite {
  enabled: boolean;
  fallback_url: string | null;
  status_callback: string | null;
  status_callback_events: PvCallbackEvent[];
}

/**
 * A number is answered by a server (`voice_url`) or by a flow (`flow_id`).
 * Sending both is refused; setting one clears the other.
 */
export type PvNumberWrite = PvNumberCommonWrite &
  ({ voice_url: string; voice_method: PvHttpMethod } | { flow_id: string });

/* ─── Developers ───────────────────────────────────────────────────────── */

export const PV_SCOPES = [
  'calls:read',
  'calls:write',
  'numbers:read',
  'numbers:write',
  'recordings:read',
  'webhooks:read',
  'webhooks:write',
  'usage:read',
] as const;
export type PvScope = (typeof PV_SCOPES)[number];

export interface PvApiKey {
  id: string;
  name: string;
  prefix: string;
  /** Empty means every scope. */
  scopes: string[];
  createdAt: string | null;
  lastUsedAt: string | null;
  expiresAt: string | null;
  revokedAt: string | null;
}

/** A key just created. `key` is the full key, returned this once. */
export interface PvCreatedApiKey {
  record: PvApiKey;
  key: string;
}

export interface PvSigningSecret {
  id: string;
  createdAt: string | null;
  retiredAt: string | null;
  last4: string;
}

/** A signing secret just created. `secret` is returned this once. */
export interface PvCreatedSigningSecret {
  record: PvSigningSecret;
  secret: string;
}

export const PV_DELIVERY_STATUSES = ['pending', 'delivered', 'failed'] as const;
export type PvDeliveryStatus = (typeof PV_DELIVERY_STATUSES)[number];

export const PV_DELIVERY_KINDS = ['status', 'recording'] as const;
export type PvDeliveryKind = (typeof PV_DELIVERY_KINDS)[number];

export interface PvDelivery {
  id: string;
  kind: string;
  callSid: string | null;
  url: string;
  event: string | null;
  status: string;
  attempts: number;
  lastStatusCode: number | null;
  lastLatencyMs: number | null;
  lastError: string | null;
  createdAt: string | null;
  nextAttemptAt: string | null;
  deliveredAt: string | null;
}

/** One attempt at a delivery. */
export interface PvDeliveryAttempt {
  attempt: number;
  at: string | null;
  statusCode: number | null;
  latencyMs: number | null;
  error: string | null;
}

export interface PvDeliveryDetail extends PvDelivery {
  method: string | null;
  /** The form-encoded parameters that were sent; null when the API did not include them. */
  requestBody: string | null;
  /** The first 2 KiB of the last answer; null when there was none. */
  responseBody: string | null;
  /** The delivery this one repeats, when it was queued by a replay. */
  replayOf: string | null;
  attemptLog: PvDeliveryAttempt[];
}

export interface PvDeliveryFilters {
  callSid?: string;
  status?: string;
  kind?: string;
}

/* ─── Recordings ───────────────────────────────────────────────────────── */

export interface PvRecording {
  id: string;
  callSid: string | null;
  /** `available`, `unavailable` (no audio was stored) or `deleted`. */
  status: string;
  durationSeconds: number | null;
  createdAt: string | null;
}

/* ─── Usage ────────────────────────────────────────────────────────────── */

export interface PvUsageRow {
  calls: number;
  billedSeconds: number;
  /** Decimal string. */
  amount: string;
}

export interface PvUsageDay extends PvUsageRow {
  day: string;
}

export interface PvUsage {
  days: PvUsageDay[];
  totals: PvUsageRow | null;
  currency: string | null;
}
