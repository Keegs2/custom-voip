/**
 * Programmable Voice — the public `/v2` API, called with the portal session.
 * Contract: docs/PV_FOUNDATION_CONTRACT.md K6 (routes and conventions).
 *
 * - Paths are `/v2/...` under the client's `/api` base, so the browser asks
 *   for `/api/v2/...` and the proxy hands `/v2/...` to the API.
 * - `customerId` is sent as `?customer_id=` only for a platform
 *   administrator who is looking at one customer; a customer's own session
 *   is scoped by the API and sends nothing.
 * - Every response is read field by field into `src/types/pv.ts`, so a
 *   missing or renamed field shows as "not available", never as a crash.
 * - Every POST carries an `Idempotency-Key`, except the two that return a
 *   secret (a new API key, a new signing secret).
 */
import { ApiError, apiRequest } from './client';
import type {
  JsonObject,
  JsonValue,
  PvAccount,
  PvApiKey,
  PvAttachableNumber,
  PvCall,
  PvCallAction,
  PvCallCreate,
  PvCallEvent,
  PvCallFilters,
  PvCreatedApiKey,
  PvCreatedSigningSecret,
  PvDelivery,
  PvDeliveryAttempt,
  PvDeliveryDetail,
  PvDeliveryFilters,
  PvNumber,
  PvNumberWrite,
  PvPage,
  PvQualityDirection,
  PvRecording,
  PvSigningSecret,
  PvUsage,
  PvUsageRow,
} from '../types/pv';
import {
  PV_FLOW_BLOCK_TYPES,
  PV_FLOW_DAYS,
  PV_FLOW_VOICES,
  type PvCallFlowRef,
  type PvFlow,
  type PvFlowBlockType,
  type PvFlowDay,
  type PvFlowGraph,
  type PvFlowGraphEdge,
  type PvFlowGraphNode,
  type PvFlowIssue,
  type PvFlowRef,
  type PvFlowSummary,
  type PvFlowTemplate,
  type PvFlowVersion,
  type PvFlowVoice,
  type PvFlowWindow,
} from '../types/pvFlow';

/** The customer an administrator is looking at; undefined for a customer's own session. */
export type PvCustomer = number | undefined;

type Query = Record<string, string | number | undefined>;

const PAGE_LIMIT = 50;
const MAX_LIMIT = 200;

/* ─── Request helpers ──────────────────────────────────────────────────── */

function pvPath(path: string, customerId: PvCustomer, query: Query = {}): string {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined && value !== '') params.set(name, String(value));
  }
  if (customerId !== undefined) params.set('customer_id', String(customerId));
  const qs = params.toString();
  return `/v2${path}${qs ? `?${qs}` : ''}`;
}

function get(path: string, customerId: PvCustomer, query?: Query): Promise<unknown> {
  return apiRequest<unknown>('GET', pvPath(path, customerId, query));
}

/**
 * `idempotencyKey` is left out only for the two requests that return a
 * secret: the API never stores those answers, so a repeat with the same key
 * would be refused (409 `response_not_stored`) rather than replayed.
 */
function post(path: string, customerId: PvCustomer, body: unknown, idempotencyKey?: string): Promise<unknown> {
  const headers = idempotencyKey === undefined ? undefined : { 'Idempotency-Key': idempotencyKey };
  return apiRequest<unknown>('POST', pvPath(path, customerId), body, headers);
}

/** A fresh idempotency key for one attempt at one action. */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

/* ─── Errors (`{"error": {code, message, request_id, doc_url}}`) ───────── */

function errorEnvelope(error: unknown): Record<string, unknown> | null {
  if (!(error instanceof ApiError)) return null;
  const envelope = asRecord(asRecord(error.raw).error);
  return Object.keys(envelope).length > 0 ? envelope : null;
}

/** The stable error code of a failed `/v2` request, or null. */
export function pvErrorCode(error: unknown): string | null {
  return text(errorEnvelope(error)?.code);
}

/** The request id of a failed `/v2` request, to quote to support, or null. */
export function pvRequestId(error: unknown): string | null {
  return text(errorEnvelope(error)?.request_id);
}

/* ─── Field readers ────────────────────────────────────────────────────── */

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function text(value: unknown): string | null {
  if (typeof value === 'string') return value === '' ? null : value;
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return null;
}

function numberOf(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function textList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}

function isJson(value: unknown): value is JsonValue {
  if (value === null) return true;
  if (typeof value === 'string' || typeof value === 'boolean') return true;
  if (typeof value === 'number') return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(isJson);
  if (typeof value === 'object') return Object.values(value).every(isJson);
  return false;
}

function jsonObject(value: unknown): JsonObject {
  const record = asRecord(value);
  return isJson(record) ? (record as JsonObject) : {};
}

function readPage<T>(raw: unknown, readItem: (item: unknown) => T | null): PvPage<T> {
  const body = asRecord(raw);
  const rows = Array.isArray(body.data) ? body.data : [];
  const data: T[] = [];
  for (const row of rows) {
    const item = readItem(row);
    if (item !== null) data.push(item);
  }
  return { data, nextCursor: text(body.next_cursor) };
}

/** Reads every page of a short list (numbers, keys, secrets, a call's events). */
async function readAll<T>(fetchPage: (cursor: string | undefined) => Promise<PvPage<T>>, maxPages: number): Promise<T[]> {
  const all: T[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < maxPages; page += 1) {
    const result = await fetchPage(cursor);
    all.push(...result.data);
    if (result.nextCursor === null) break;
    cursor = result.nextCursor;
  }
  return all;
}

/* ─── Account and usage ────────────────────────────────────────────────── */

export async function getAccount(customerId: PvCustomer): Promise<PvAccount> {
  const raw = asRecord(await get('/account', customerId));
  const limits = asRecord(raw.limits);
  const pricing = asRecord(raw.pricing);
  const features = asRecord(raw.features);
  const balance = asRecord(raw.balance);
  const available = text(balance.available);
  return {
    accountSid: text(raw.account_sid) ?? '',
    name: text(raw.name) ?? '',
    status: text(raw.status) ?? '',
    limits: {
      callsPerSecond: numberOf(limits.calls_per_second),
      callsPerMinute: numberOf(limits.calls_per_minute),
      concurrentCalls: numberOf(limits.concurrent_calls),
      maxCallSeconds: numberOf(limits.max_call_seconds),
    },
    pricing: { perCallFee: text(pricing.per_call_fee), currency: text(pricing.currency) },
    balance: available === null ? null : { available, currency: text(balance.currency) },
    internationalCalling: typeof features.international_calling === 'boolean' ? features.international_calling : null,
    helloUrl: text(raw.hello_url),
  };
}

function readUsageRow(value: unknown): PvUsageRow | null {
  const row = asRecord(value);
  const calls = numberOf(row.calls);
  if (calls === null) return null;
  return { calls, billedSeconds: numberOf(row.billed_seconds) ?? 0, amount: text(row.amount) ?? '0' };
}

/** `GET /v2/usage?from&to&group_by=day`; `from` and `to` are UTC days (`YYYY-MM-DD`), both included. */
export async function getUsage(customerId: PvCustomer, from: string, to: string): Promise<PvUsage> {
  const raw = asRecord(await get('/usage', customerId, { from, to, group_by: 'day' }));
  const days = (Array.isArray(raw.data) ? raw.data : []).flatMap((value) => {
    const row = readUsageRow(value);
    const day = text(asRecord(value).date);
    return row === null || day === null ? [] : [{ ...row, day }];
  });
  return { days, totals: readUsageRow(raw.totals), currency: text(raw.currency) };
}

/* ─── Flow references on numbers and calls ─────────────────────────────── */

function readFlowRef(value: unknown): PvFlowRef | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  return id === null ? null : { id, name: text(raw.name) ?? 'Untitled flow' };
}

function readCallFlowRef(value: unknown): PvCallFlowRef | null {
  const ref = readFlowRef(value);
  return ref === null ? null : { ...ref, version: numberOf(asRecord(value).version) };
}

/* ─── Calls ────────────────────────────────────────────────────────────── */

/** `quality`: `{inbound, outbound}`, each `{mos, loss_percent, jitter_ms}` or null. */
function readQuality(value: unknown): PvQualityDirection[] | null {
  const directions = Object.entries(asRecord(value)).flatMap(([name, stats]) => {
    const fields = asRecord(stats);
    const direction: PvQualityDirection = {
      name,
      mos: numberOf(fields.mos),
      lossPercent: numberOf(fields.loss_percent),
      jitterMs: numberOf(fields.jitter_ms),
    };
    return direction.mos === null && direction.lossPercent === null && direction.jitterMs === null ? [] : [direction];
  });
  return directions.length > 0 ? directions : null;
}

function readCall(value: unknown): PvCall | null {
  const raw = asRecord(value);
  const callSid = text(raw.call_sid);
  if (callSid === null) return null;
  return {
    callSid,
    parentCallSid: text(raw.parent_call_sid),
    direction: text(raw.direction) ?? '',
    from: text(raw.from) ?? text(raw.from_number) ?? '',
    to: text(raw.to) ?? text(raw.to_number) ?? '',
    status: text(raw.status) ?? '',
    numberDid: text(raw.number_did),
    voiceUrl: text(raw.voice_url),
    voiceMethod: text(raw.voice_method),
    fallbackUrl: text(raw.fallback_url),
    statusCallback: text(raw.status_callback),
    statusCallbackEvents: textList(raw.status_callback_events),
    ringTimeoutSeconds: numberOf(raw.ring_timeout_seconds),
    maxDurationSeconds: numberOf(raw.max_duration_seconds),
    queuedAt: text(raw.queued_at),
    startedAt: text(raw.started_at),
    answeredAt: text(raw.answered_at),
    endedAt: text(raw.ended_at),
    durationSeconds: numberOf(raw.duration_seconds),
    hangupCause: text(raw.hangup_cause),
    sipCode: numberOf(raw.sip_code),
    failureReason: text(raw.failure_reason),
    price: text(raw.price),
    priceUnit: text(raw.price_unit),
    billedSeconds: numberOf(raw.billed_seconds),
    ratedAt: text(raw.rated_at),
    createdAt: text(raw.created_at),
    quality: readQuality(raw.quality),
    legs: textList(raw.legs),
    flow: readCallFlowRef(raw.flow),
  };
}

function requireCall(value: unknown): PvCall {
  const call = readCall(value);
  if (call === null) throw new Error('The API answered without a call.');
  return call;
}

export async function listCalls(
  customerId: PvCustomer,
  filters: PvCallFilters = {},
  cursor?: string,
  limit: number = PAGE_LIMIT,
): Promise<PvPage<PvCall>> {
  const raw = await get('/calls', customerId, {
    status: filters.status,
    direction: filters.direction,
    from: filters.from,
    to: filters.to,
    number: filters.number,
    parent_call_sid: filters.parentCallSid,
    started_after: filters.startedAfter,
    started_before: filters.startedBefore,
    limit,
    cursor,
  });
  return readPage(raw, readCall);
}

export async function getCall(customerId: PvCustomer, callSid: string): Promise<PvCall> {
  return requireCall(await get(`/calls/${encodeURIComponent(callSid)}`, customerId));
}

function readEvent(value: unknown): PvCallEvent | null {
  const raw = asRecord(value);
  const eventId = text(raw.event_id);
  const type = text(raw.type);
  const at = text(raw.at);
  if (eventId === null || type === null || at === null) return null;
  return { eventId, type, at, seq: numberOf(raw.seq) ?? 0, detail: jsonObject(raw.detail) };
}

/** The whole timeline of one call, oldest first. */
export async function listCallEvents(customerId: PvCustomer, callSid: string): Promise<PvCallEvent[]> {
  const path = `/calls/${encodeURIComponent(callSid)}/events`;
  return readAll(async (cursor) => readPage(await get(path, customerId, { limit: MAX_LIMIT, cursor }), readEvent), 25);
}

export async function createCall(customerId: PvCustomer, body: PvCallCreate, idempotencyKey: string): Promise<PvCall> {
  return requireCall(await post('/calls', customerId, body, idempotencyKey));
}

export async function sendCallAction(
  customerId: PvCustomer,
  callSid: string,
  action: PvCallAction,
  idempotencyKey: string,
): Promise<void> {
  await post(`/calls/${encodeURIComponent(callSid)}/actions`, customerId, action, idempotencyKey);
}

/* ─── Numbers ──────────────────────────────────────────────────────────── */

function readNumber(value: unknown): PvNumber | null {
  const raw = asRecord(value);
  const did = text(raw.did);
  if (did === null) return null;
  return {
    did,
    enabled: raw.enabled === true,
    voiceUrl: text(raw.voice_url),
    voiceMethod: text(raw.voice_method),
    fallbackUrl: text(raw.fallback_url),
    statusCallback: text(raw.status_callback),
    statusCallbackEvents: textList(raw.status_callback_events),
    createdAt: text(raw.created_at),
    flow: readFlowRef(raw.flow),
  };
}

function numberPath(did: string): string {
  return `/numbers/${encodeURIComponent(did)}`;
}

export async function listNumbers(customerId: PvCustomer): Promise<PvNumber[]> {
  return readAll(async (cursor) => readPage(await get('/numbers', customerId, { limit: MAX_LIMIT, cursor }), readNumber), 25);
}

/** `GET /v2/numbers/attachable`: numbers assigned to the account that can be attached. */
export async function listAttachableNumbers(customerId: PvCustomer): Promise<PvAttachableNumber[]> {
  const page = readPage(await get('/numbers/attachable', customerId), (value): PvAttachableNumber | null => {
    const did = text(asRecord(value).did);
    return did === null ? null : { did, label: text(asRecord(value).label) ?? did };
  });
  return page.data;
}

export async function attachNumber(
  customerId: PvCustomer,
  did: string,
  fields: PvNumberWrite,
  idempotencyKey: string,
): Promise<void> {
  await post('/numbers', customerId, { did, ...fields }, idempotencyKey);
}

export async function updateNumber(customerId: PvCustomer, did: string, fields: Partial<PvNumberWrite>): Promise<void> {
  await apiRequest<unknown>('PATCH', pvPath(numberPath(did), customerId), fields);
}

export async function detachNumber(customerId: PvCustomer, did: string): Promise<void> {
  await apiRequest<unknown>('DELETE', pvPath(numberPath(did), customerId));
}

/* ─── API keys ─────────────────────────────────────────────────────────── */

function readKey(value: unknown): PvApiKey | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  if (id === null) return null;
  return {
    id,
    name: text(raw.name) ?? '',
    prefix: text(raw.prefix) ?? '',
    scopes: textList(raw.scopes),
    createdAt: text(raw.created_at),
    lastUsedAt: text(raw.last_used_at),
    expiresAt: text(raw.expires_at),
    revokedAt: text(raw.revoked_at),
  };
}

export async function listKeys(customerId: PvCustomer): Promise<PvApiKey[]> {
  return readAll(async (cursor) => readPage(await get('/keys', customerId, { limit: MAX_LIMIT, cursor }), readKey), 25);
}

/**
 * `POST /v2/keys`. The full key comes back this once, in `key`. Call it
 * directly (never through a mutation) and keep the result in component
 * state only.
 */
export async function createKey(customerId: PvCustomer, body: { name: string; scopes: string[] }): Promise<PvCreatedApiKey> {
  const raw = asRecord(await post('/keys', customerId, body));
  const key = text(raw.key);
  const record = readKey(raw);
  if (key === null || record === null) throw new Error('The key was created, but the API did not return it.');
  return { record, key };
}

export async function revokeKey(customerId: PvCustomer, id: string): Promise<void> {
  await apiRequest<unknown>('DELETE', pvPath(`/keys/${encodeURIComponent(id)}`, customerId));
}

/* ─── Signing secrets ──────────────────────────────────────────────────── */

function readSecret(value: unknown): PvSigningSecret | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  if (id === null) return null;
  return { id, createdAt: text(raw.created_at), retiredAt: text(raw.retired_at), last4: text(raw.last4) ?? '' };
}

export async function listSigningSecrets(customerId: PvCustomer): Promise<PvSigningSecret[]> {
  return readAll(
    async (cursor) => readPage(await get('/signing-secrets', customerId, { limit: MAX_LIMIT, cursor }), readSecret),
    5,
  );
}

/**
 * `POST /v2/signing-secrets`. The secret comes back this once. Call it
 * directly (never through a mutation) and keep the result in component
 * state only.
 */
export async function createSigningSecret(customerId: PvCustomer): Promise<PvCreatedSigningSecret> {
  const raw = asRecord(await post('/signing-secrets', customerId, {}));
  const secret = text(raw.secret);
  const record = readSecret(raw);
  if (secret === null || record === null) throw new Error('The secret was created, but the API did not return it.');
  return { record, secret };
}

export async function retireSigningSecret(customerId: PvCustomer, id: string): Promise<void> {
  await apiRequest<unknown>('DELETE', pvPath(`/signing-secrets/${encodeURIComponent(id)}`, customerId));
}

/* ─── Webhook deliveries ───────────────────────────────────────────────── */

function readDelivery(value: unknown): PvDelivery | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  if (id === null) return null;
  return {
    id,
    kind: text(raw.kind) ?? '',
    callSid: text(raw.call_sid),
    url: text(raw.url) ?? '',
    event: text(raw.event),
    status: text(raw.status) ?? '',
    attempts: numberOf(raw.attempts) ?? 0,
    lastStatusCode: numberOf(raw.last_status_code),
    lastLatencyMs: numberOf(raw.last_latency_ms),
    lastError: text(raw.last_error),
    createdAt: text(raw.created_at),
    nextAttemptAt: text(raw.next_attempt_at),
    deliveredAt: text(raw.delivered_at),
  };
}

export async function listDeliveries(
  customerId: PvCustomer,
  filters: PvDeliveryFilters = {},
  cursor?: string,
  limit: number = PAGE_LIMIT,
): Promise<PvPage<PvDelivery>> {
  const raw = await get('/webhooks/deliveries', customerId, {
    call_sid: filters.callSid,
    status: filters.status,
    kind: filters.kind,
    limit,
    cursor,
  });
  return readPage(raw, readDelivery);
}

export async function getDelivery(customerId: PvCustomer, id: string): Promise<PvDeliveryDetail> {
  const raw = asRecord(await get(`/webhooks/deliveries/${encodeURIComponent(id)}`, customerId));
  const delivery = readDelivery(raw);
  if (delivery === null) throw new Error('The API answered without a delivery.');
  const attemptLog = (Array.isArray(raw.attempt_log) ? raw.attempt_log : []).map((value, index): PvDeliveryAttempt => {
    const attempt = asRecord(value);
    return {
      attempt: numberOf(attempt.attempt) ?? index + 1,
      at: text(attempt.at),
      statusCode: numberOf(attempt.status_code),
      latencyMs: numberOf(attempt.latency_ms),
      error: text(attempt.error),
    };
  });
  return {
    ...delivery,
    method: text(raw.method),
    requestBody: typeof raw.request_body === 'string' ? raw.request_body : null,
    responseBody: typeof raw.last_response_body === 'string' ? raw.last_response_body : null,
    replayOf: text(raw.replay_of),
    attemptLog,
  };
}

export async function replayDelivery(customerId: PvCustomer, id: string, idempotencyKey: string): Promise<void> {
  await post(`/webhooks/deliveries/${encodeURIComponent(id)}/replay`, customerId, {}, idempotencyKey);
}

/* ─── Recordings ───────────────────────────────────────────────────────── */

function readRecording(value: unknown): PvRecording | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  if (id === null) return null;
  return {
    id,
    callSid: text(raw.call_sid),
    status: text(raw.status) ?? '',
    durationSeconds: numberOf(raw.duration_seconds),
    createdAt: text(raw.created_at),
  };
}

export async function listRecordings(
  customerId: PvCustomer,
  callSid?: string,
  cursor?: string,
  limit: number = PAGE_LIMIT,
): Promise<PvPage<PvRecording>> {
  return readPage(await get('/recordings', customerId, { call_sid: callSid, limit, cursor }), readRecording);
}

export async function deleteRecording(customerId: PvCustomer, id: string): Promise<void> {
  await apiRequest<unknown>('DELETE', pvPath(`/recordings/${encodeURIComponent(id)}`, customerId));
}

/** A short-lived media URL for one recording. */
export interface PvMediaLink {
  /** What the browser requests (`<audio src>` or a download link). */
  url: string;
  /** Epoch ms after which the link no longer works. */
  expires_at: number;
}

/**
 * `POST /v2/recordings/{id}/media-link`: the short-lived tokenised URL of one
 * recording. Asked for at the moment of use (Play / Download), never ahead.
 * The session token is never part of it.
 */
export async function getRecordingMediaLink(customerId: PvCustomer, id: string): Promise<PvMediaLink> {
  const raw = asRecord(
    await post(`/recordings/${encodeURIComponent(id)}/media-link`, customerId, {}, newIdempotencyKey()),
  );
  const link = text(raw.url);
  if (link === null) throw new Error('The API did not return a link for this recording.');
  // A path is relative to the API's root; the browser reaches the API under `/api`.
  const absolute = /^https?:\/\//i.test(link) || link.startsWith('/api/');
  const url = absolute ? link : `/api${link.startsWith('/') ? '' : '/'}${link}`;
  return { url, expires_at: Date.now() + (numberOf(raw.expires_in) ?? 120) * 1000 };
}

/* ─── Flows (docs/PV_FLOWS_CONTRACT.md F2, F3; portal session only) ─────── */

function oneOf<T extends string>(value: unknown, allowed: readonly T[], fallback: T): T {
  return typeof value === 'string' && (allowed as readonly string[]).includes(value) ? (value as T) : fallback;
}

function finite(value: unknown, fallback: number): number {
  return numberOf(value) ?? fallback;
}

function plain(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function readWindow(value: unknown): PvFlowWindow {
  const raw = asRecord(value);
  return {
    days: textList(raw.days).filter((day): day is PvFlowDay => (PV_FLOW_DAYS as readonly string[]).includes(day)),
    start: plain(raw.start),
    end: plain(raw.end),
  };
}

/** One block of a stored graph, field by field; null for a block the portal does not know. */
function readGraphNode(value: unknown): PvFlowGraphNode | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  const type = raw.type;
  if (id === null || typeof type !== 'string' || !(PV_FLOW_BLOCK_TYPES as readonly string[]).includes(type)) return null;
  const config = asRecord(raw.config);
  const label = typeof raw.label === 'string' && raw.label !== '' ? raw.label : undefined;
  const base = { id, x: finite(raw.x, 0), y: finite(raw.y, 0), ...(label === undefined ? {} : { label }) };
  const voice = (): PvFlowVoice => oneOf(config.voice, PV_FLOW_VOICES, 'default');
  switch (type as PvFlowBlockType) {
    case 'start':
      return { ...base, type: 'start', config: {} };
    case 'say':
      return { ...base, type: 'say', config: { text: plain(config.text), voice: voice() } };
    case 'play':
      return { ...base, type: 'play', config: { url: plain(config.url) } };
    case 'pause':
      return { ...base, type: 'pause', config: { seconds: finite(config.seconds, 1) } };
    case 'menu':
      return {
        ...base,
        type: 'menu',
        config: { prompt: plain(config.prompt), voice: voice(), timeout: finite(config.timeout, 5), repeat: finite(config.repeat, 2) },
      };
    case 'hours':
      return {
        ...base,
        type: 'hours',
        config: { tz: plain(config.tz), windows: (Array.isArray(config.windows) ? config.windows : []).map(readWindow) },
      };
    case 'caller':
      return { ...base, type: 'caller', config: { numbers: textList(config.numbers) } };
    case 'forward':
      return {
        ...base,
        type: 'forward',
        config: {
          numbers: textList(config.numbers),
          ring: oneOf(config.ring, ['all', 'in_order'] as const, 'all'),
          timeout: finite(config.timeout, 25),
          caller_id: text(config.caller_id),
          record: config.record === true,
          announce_recording: config.announce_recording !== false,
        },
      };
    case 'message':
      return {
        ...base,
        type: 'message',
        config: { prompt: plain(config.prompt), voice: voice(), max_seconds: finite(config.max_seconds, 120) },
      };
    case 'handoff':
      return { ...base, type: 'handoff', config: { url: plain(config.url), method: oneOf(config.method, ['POST', 'GET'] as const, 'POST') } };
    case 'hangup':
      return { ...base, type: 'hangup', config: {} };
  }
}

function readGraph(value: unknown): PvFlowGraph {
  const raw = asRecord(value);
  const nodes = (Array.isArray(raw.nodes) ? raw.nodes : []).flatMap((node) => {
    const read = readGraphNode(node);
    return read === null ? [] : [read];
  });
  const edges = (Array.isArray(raw.edges) ? raw.edges : []).flatMap((edge): PvFlowGraphEdge[] => {
    const fields = asRecord(edge);
    const source = text(fields.source);
    const handle = text(fields.handle);
    const target = text(fields.target);
    return source === null || handle === null || target === null ? [] : [{ source, handle, target }];
  });
  const viewport = asRecord(raw.viewport);
  return {
    schema: 1,
    nodes,
    edges,
    viewport: { x: finite(viewport.x, 0), y: finite(viewport.y, 0), zoom: finite(viewport.zoom, 1) },
  };
}

function readIssues(value: unknown): PvFlowIssue[] {
  return (Array.isArray(value) ? value : []).flatMap((item): PvFlowIssue[] => {
    const raw = asRecord(item);
    const message = text(raw.message);
    if (message === null) return [];
    return [
      {
        nodeId: text(raw.node_id),
        field: text(raw.field),
        code: text(raw.code) ?? '',
        level: raw.level === 'warning' ? 'warning' : 'error',
        message,
      },
    ];
  });
}

function readFlowSummary(value: unknown): PvFlowSummary | null {
  const raw = asRecord(value);
  const id = text(raw.id);
  if (id === null) return null;
  return {
    id,
    name: text(raw.name) ?? 'Untitled flow',
    status: text(raw.status) ?? 'draft',
    liveVersion: numberOf(raw.live_version),
    hasUnpublishedChanges: raw.has_unpublished_changes === true,
    numbers: textList(raw.numbers),
    updatedAt: text(raw.updated_at),
  };
}

function requireFlow(value: unknown): PvFlow {
  const summary = readFlowSummary(value);
  if (summary === null) throw new Error('The API answered without a flow.');
  const raw = asRecord(value);
  return { ...summary, graph: readGraph(raw.graph), issues: readIssues(raw.issues) };
}

function flowPath(id: string, rest = ''): string {
  return `/flows/${encodeURIComponent(id)}${rest}`;
}

/**
 * The validation results of a refused save or publish: a 422 carries them in
 * a top-level `issues` beside the usual `error` envelope. Null when the
 * failure is something else.
 */
export function pvFlowIssues(error: unknown): PvFlowIssue[] | null {
  if (!(error instanceof ApiError) || error.status !== 422) return null;
  const raw = asRecord(error.raw);
  return Array.isArray(raw.issues) ? readIssues(raw.issues) : null;
}

export async function listFlows(customerId: PvCustomer): Promise<PvFlowSummary[]> {
  return readAll(async (cursor) => readPage(await get('/flows', customerId, { limit: MAX_LIMIT, cursor }), readFlowSummary), 5);
}

export async function listFlowTemplates(customerId: PvCustomer): Promise<PvFlowTemplate[]> {
  const page = readPage(await get('/flows/templates', customerId), (value): PvFlowTemplate | null => {
    const raw = asRecord(value);
    const key = text(raw.key);
    return key === null ? null : { key, name: text(raw.name) ?? key, description: text(raw.description) ?? '' };
  });
  return page.data;
}

export async function createFlow(
  customerId: PvCustomer,
  body: { name: string; template?: string },
  idempotencyKey: string,
): Promise<PvFlow> {
  return requireFlow(await post('/flows', customerId, body, idempotencyKey));
}

export async function getFlow(customerId: PvCustomer, id: string): Promise<PvFlow> {
  return requireFlow(await get(flowPath(id), customerId));
}

/** `PUT /v2/flows/{id}`: saves the draft. Send only what changed. */
export async function saveFlow(customerId: PvCustomer, id: string, body: { name?: string; graph?: PvFlowGraph }): Promise<PvFlow> {
  return requireFlow(await apiRequest<unknown>('PUT', pvPath(flowPath(id), customerId), body));
}

/** Makes the saved draft the live version. A 422 `flow_invalid` carries `issues` (`pvFlowIssues`). */
export async function publishFlow(customerId: PvCustomer, id: string, idempotencyKey: string): Promise<PvFlow> {
  return requireFlow(await post(flowPath(id, '/publish'), customerId, {}, idempotencyKey));
}

export async function duplicateFlow(customerId: PvCustomer, id: string, idempotencyKey: string): Promise<PvFlow> {
  return requireFlow(await post(flowPath(id, '/duplicate'), customerId, {}, idempotencyKey));
}

export async function listFlowVersions(customerId: PvCustomer, id: string): Promise<PvFlowVersion[]> {
  const page = readPage(await get(flowPath(id, '/versions'), customerId), (value): PvFlowVersion | null => {
    const raw = asRecord(value);
    const version = numberOf(raw.version);
    if (version === null) return null;
    return { version, publishedAt: text(raw.published_at), publishedBy: text(raw.published_by), isLive: raw.is_live === true };
  });
  return page.data;
}

/** The draft becomes that version's graph; nothing is published. */
export async function restoreFlowVersion(
  customerId: PvCustomer,
  id: string,
  version: number,
  idempotencyKey: string,
): Promise<PvFlow> {
  return requireFlow(await post(flowPath(id, `/versions/${version}/restore`), customerId, {}, idempotencyKey));
}

/** 409 `flow_in_use` while a number uses the flow. */
export async function deleteFlow(customerId: PvCustomer, id: string): Promise<void> {
  await apiRequest<unknown>('DELETE', pvPath(flowPath(id), customerId));
}
