import type {
  Account,
  AgentRun,
  AgentStatus,
  Api,
  Backend,
  BillingRun,
  CallRecord,
  Channel,
  EventsPage,
  Health,
  JsonObject,
  JsonValue,
  RateRow,
  RunAccepted,
  RunRequest,
  ServiceInfo,
} from './types';

/** `code` is the service's error code, or `network` when no response arrived. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

/** One plain sentence for any failure, for showing to the person watching. */
export function describeError(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Something unexpected went wrong. Try again.';
  if (error.code === 'network') return 'The service could not be reached. Check that it is running, then try again.';
  if (error.status === 401) return 'The admin token was not accepted. Sign in again.';
  if (error.code === 'busy') return 'The agent is still busy with its previous run. Wait for it to finish, then try again.';
  if (error.code === 'agent_unreachable') return 'The agent could not be reached. Check that the agent is running.';
  return error.message;
}

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

async function request(
  path: string,
  options: { method?: 'GET' | 'POST'; token?: string; body?: unknown; onUnauthorized?: () => void } = {},
): Promise<unknown> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (options.token !== undefined) headers.Authorization = `Bearer ${options.token}`;
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';

  let response: Response;
  try {
    response = await fetch(path, {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      cache: 'no-store',
    });
  } catch {
    throw new ApiError(0, 'network', 'The service could not be reached.');
  }

  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    if (response.status === 401) options.onUnauthorized?.();
    const code = isObject(payload) && typeof payload.error === 'string' ? payload.error : `http_${response.status}`;
    const message =
      isObject(payload) && typeof payload.message === 'string'
        ? payload.message
        : `The service answered with an error (${response.status}).`;
    throw new ApiError(response.status, code, message);
  }
  return payload;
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

/**
 * The contract says what `/v1/info` carries but not how the fields are
 * named. This reads the names that follow the contract's own vocabulary and
 * leaves anything absent as null, which the page shows as "not reported".
 */
function readInfo(payload: unknown): ServiceInfo {
  const raw = isObject(payload) ? payload : {};
  const limits = isObject(raw.limits) ? raw.limits : raw;
  const table = isObject(raw.rates) ? raw.rates : raw;
  const rateRows = Array.isArray(table.rates) ? table.rates : [];
  const topups = Array.isArray(raw.topup_amounts) ? raw.topup_amounts : [];

  return {
    network: text(raw.network),
    driver: text(raw.driver),
    payTo: text(raw.pay_to),
    facilitatorUrl: text(raw.facilitator_url),
    maxCallSeconds: wholeNumber(limits.max_call_seconds),
    openInitialSeconds: wholeNumber(limits.open_initial_seconds),
    openExtendSeconds: wholeNumber(limits.open_extend_seconds),
    openGraceSeconds: wholeNumber(limits.open_grace_seconds),
    topupAmountsUsd: topups
      .map((item) => (isObject(item) ? text(item.amount_usd) : text(item)))
      .filter((item): item is string => item !== null),
    incrementSeconds: wholeNumber(table.increment_seconds),
    rates: rateRows.filter(isObject).map(
      (row): RateRow => ({
        prefix: text(row.prefix) ?? '',
        label: text(row.label) ?? '',
        rate_per_minute_usd: text(row.rate_per_minute_usd) ?? '',
        connect_fee_usd: text(row.connect_fee_usd) ?? '',
      }),
    ),
  };
}

function connect(token: string, onUnauthorized: () => void): Api {
  const admin = (path: string, method: 'GET' | 'POST' = 'GET', body?: unknown): Promise<unknown> =>
    request(path, { method, token, body, onUnauthorized });

  return {
    health: async () => (await request('/health')) as Health,
    info: async () => readInfo(await request('/v1/info')),
    account: async (address) => (await request(`/v1/accounts/${encodeURIComponent(address)}`)) as Account,
    events: async (after, limit) => (await admin(`/v1/admin/events?after=${after}&limit=${limit}`)) as EventsPage,
    calls: async (limit, offset) =>
      readList<CallRecord>(await admin(`/v1/admin/calls?limit=${limit}&offset=${offset}`), 'calls'),
    call: async (callId) => (await admin(`/v1/admin/calls/${encodeURIComponent(callId)}`)) as CallRecord,
    channels: async () => readList<Channel>(await admin('/v1/admin/channels'), 'channels'),
    billingRuns: async () => readList<BillingRun>(await admin('/v1/admin/billing-runs'), 'billing_runs'),
    runBilling: async () => (await admin('/v1/admin/billing-runs', 'POST')) as BillingRun,
    agentStatus: async () => (await admin('/v1/admin/agent/status')) as AgentStatus,
    agentRun: async (run: RunRequest) => (await admin('/v1/admin/agent/run', 'POST', run)) as RunAccepted,
    agentRunState: async (runId) => (await admin(`/v1/admin/agent/runs/${encodeURIComponent(runId)}`)) as AgentRun,
  };
}

export const httpBackend: Backend = {
  verify: async (token) => {
    await request('/v1/admin/events?after=0&limit=1', { token });
  },
  connect,
};
