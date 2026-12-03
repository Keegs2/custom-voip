/**
 * Payphone API client — the `/payphone` routes of the platform API and
 * nothing else (docs/PAYPHONE_TAB_CONTRACT.md P2). The platform API proxies
 * an allow-listed set of the x402 demo's routes and holds the demo's admin
 * token itself: this module sends only the normal session (`apiRequest`).
 *
 * Errors keep the portal's `ApiError`; `payphoneErrorCode` reads the body's
 * `error` code (`busy`, `payphone_unreachable`, `payphone_not_configured`,
 * `payphone_misconfigured`, or one of the demo's own codes).
 */
import { ApiError, apiRequest } from './client';
import type {
  AgentRun,
  AgentStatus,
  BillingRun,
  CallRecord,
  JsonObject,
  JsonValue,
  PaymentChannel,
  PayphoneEventsPage,
  PayphoneHealth,
  PayphoneInfo,
  PayphoneScheme,
  PayphoneStatus,
  PayphoneSummary,
  PrepaidAccount,
  RunAccepted,
  RunRequest,
  SchemeTotal,
} from '../types/payphone';

const DEMO = '/payphone/demo';

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The `{"error", "message"}` body, bare or wrapped in FastAPI's `detail`. */
function errorBody(error: ApiError): JsonObject | null {
  if (!isObject(error.raw)) return null;
  return isObject(error.raw.detail) ? error.raw.detail : error.raw;
}

/** The error code of a failed `/payphone` request, or null when the body carries none. */
export function payphoneErrorCode(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const code = errorBody(error)?.error;
  return typeof code === 'string' ? code : null;
}

/** The plain sentence the server sent with a failed `/payphone` request, if any. */
export function payphoneErrorMessage(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const message = errorBody(error)?.message;
  return typeof message === 'string' && message !== '' ? message : null;
}

/** A list route answers with a bare array, or with the array under one key. */
function readList<T>(payload: unknown, key: string): T[] {
  if (Array.isArray(payload)) return payload as T[];
  if (isObject(payload) && Array.isArray(payload[key])) return payload[key] as T[];
  return [];
}

function text(value: JsonValue | undefined): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function wholeNumber(value: JsonValue | undefined): number | null {
  return typeof value === 'number' && Number.isInteger(value) ? value : null;
}

function readInfo(payload: unknown): PayphoneInfo {
  const raw = isObject(payload) ? payload : {};
  const limits = isObject(raw.limits) ? raw.limits : {};
  const topups = Array.isArray(raw.topup_amounts) ? raw.topup_amounts : [];
  return {
    network: text(raw.network),
    driver: text(raw.driver),
    payTo: text(raw.pay_to),
    maxCallSeconds: wholeNumber(limits.max_call_seconds),
    openInitialSeconds: wholeNumber(limits.open_initial_seconds),
    openExtendSeconds: wholeNumber(limits.open_extend_seconds),
    topupAmountsUsd: topups
      .map((item) => (isObject(item) ? text(item.amount_usd) : text(item)))
      .filter((item): item is string => item !== null),
  };
}

function readSchemeTotal(value: JsonValue | undefined): SchemeTotal | null {
  if (!isObject(value)) return null;
  const count = wholeNumber(value.count);
  const amountUsd = text(value.amount_usd);
  return count === null || amountUsd === null ? null : { count, amountUsd };
}

function readSummary(payload: unknown): PayphoneSummary {
  const raw = isObject(payload) ? payload : {};
  const schemes = isObject(raw.schemes) ? raw.schemes : {};
  const total = (scheme: PayphoneScheme): SchemeTotal | null => readSchemeTotal(schemes[scheme]);
  return {
    schemes: { exact: total('exact'), upto: total('upto'), 'batch-settlement': total('batch-settlement') },
    unclaimedUsd: text(raw.unclaimed_usd),
  };
}

/** `GET /payphone/status`: is Payphone set up, and is its service answering. */
export async function getPayphoneStatus(): Promise<PayphoneStatus> {
  const raw = await apiRequest<Partial<PayphoneStatus>>('GET', '/payphone/status');
  return {
    configured: raw.configured === true,
    reachable: raw.reachable === true,
    detail: typeof raw.detail === 'string' ? raw.detail : '',
  };
}

export function getPayphoneHealth(): Promise<PayphoneHealth> {
  return apiRequest<PayphoneHealth>('GET', `${DEMO}/health`);
}

export async function getPayphoneInfo(): Promise<PayphoneInfo> {
  return readInfo(await apiRequest<unknown>('GET', `${DEMO}/info`));
}

/** The prepaid ledger of one payer; `address` is a 0x address (the API validates it). */
export function getPrepaidAccount(address: string): Promise<PrepaidAccount> {
  return apiRequest<PrepaidAccount>('GET', `${DEMO}/accounts/${encodeURIComponent(address)}`);
}

/** Events after `after`, oldest first; `limit` is at most 500. */
export function listPayphoneEvents(after: number, limit: number): Promise<PayphoneEventsPage> {
  return apiRequest<PayphoneEventsPage>('GET', `${DEMO}/events?after=${after}&limit=${limit}`);
}

/** Call records, newest first. */
export async function listPayphoneCalls(limit: number, offset: number): Promise<CallRecord[]> {
  return readList<CallRecord>(await apiRequest<unknown>('GET', `${DEMO}/calls?limit=${limit}&offset=${offset}`), 'calls');
}

export function getPayphoneCall(callId: string): Promise<CallRecord> {
  return apiRequest<CallRecord>('GET', `${DEMO}/calls/${encodeURIComponent(callId)}`);
}

export async function listPaymentChannels(): Promise<PaymentChannel[]> {
  return readList<PaymentChannel>(await apiRequest<unknown>('GET', `${DEMO}/channels`), 'channels');
}

export async function listBillingRuns(): Promise<BillingRun[]> {
  return readList<BillingRun>(await apiRequest<unknown>('GET', `${DEMO}/billing-runs`), 'billing_runs');
}

/** Runs billing now: claims every finished open-ended call in one payment. */
export function runBillingNow(): Promise<BillingRun> {
  return apiRequest<BillingRun>('POST', `${DEMO}/billing-runs`);
}

export async function getPayphoneSummary(): Promise<PayphoneSummary> {
  return readSummary(await apiRequest<unknown>('GET', `${DEMO}/summary`));
}

export function getAgentStatus(): Promise<AgentStatus> {
  return apiRequest<AgentStatus>('GET', `${DEMO}/agent/status`);
}

/** Starts a scenario; 409 `busy` while the agent is still on a previous run. */
export function startAgentRun(request: RunRequest): Promise<RunAccepted> {
  return apiRequest<RunAccepted>('POST', `${DEMO}/agent/run`, request);
}

export function getAgentRun(runId: string): Promise<AgentRun> {
  return apiRequest<AgentRun>('GET', `${DEMO}/agent/runs/${encodeURIComponent(runId)}`);
}
