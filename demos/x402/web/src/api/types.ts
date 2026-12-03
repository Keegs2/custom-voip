/**
 * Wire types of the x402 demo service, mirroring demos/x402/CONTRACT.md
 * (C3 routes and events, C5 call record, C6 agent control API).
 *
 * Every amount arrives twice: `<name>_atomic` (integer string) and
 * `<name>_usd` (decimal string, 6 places). The page shows the `_usd` value.
 */

export type Scheme = 'exact' | 'upto' | 'batch-settlement';
export type Actor = 'service' | 'agent' | 'facilitator' | 'chain' | 'switch';

export const EVENT_KINDS = [
  'challenge_issued',
  'payment_verified',
  'payment_rejected',
  'payment_settled',
  'payment_released',
  'topup_credited',
  'channel_deposit',
  'channel_charged',
  'channel_credited',
  'channel_closed',
  'billing_run',
  'call_ringing',
  'call_answered',
  'call_extended',
  'call_ended',
  'cdr_rated',
  'agent_request',
  'agent_challenge',
  'agent_signed',
  'agent_run_started',
  'agent_run_finished',
] as const;
export type EventKind = (typeof EVENT_KINDS)[number];

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

export interface DemoEvent {
  id: number;
  at: string;
  actor: Actor;
  kind: EventKind;
  summary: string;
  call_id: string | null;
  payer: string | null;
  data: JsonObject;
}

export interface EventsPage {
  events: DemoEvent[];
  last_id: number;
}

export type CallMode = 'capped' | 'open';
export type CallState = 'ringing' | 'active' | 'ended';
export type SettlementStatus = 'none' | 'pending' | 'settled' | 'failed' | 'not_required';
export type BillingRunId = number | string;

export interface CallRating {
  prefix: string;
  label: string;
  rate_per_minute_usd: string;
  connect_fee_usd: string;
  increment_seconds: number;
  increments: number | null;
}

export interface CallSettlement {
  status: SettlementStatus;
  transaction: string | null;
  billing_run_id: BillingRunId | null;
  settled_at: string | null;
  error: string | null;
}

export interface CallRecord {
  id: string;
  mode: CallMode;
  state: CallState;
  to: string;
  driver: string;
  payer: string;
  scheme: Scheme;
  channel_id: string | null;
  created_at: string;
  answered_at: string | null;
  ended_at: string | null;
  billsec: number;
  hangup_cause: string | null;
  hangup_by: string | null;
  max_seconds: number | null;
  paid_through: string | null;
  authorized_atomic: string;
  authorized_usd: string;
  charged_atomic: string;
  charged_usd: string;
  rated_atomic: string | null;
  rated_usd: string | null;
  credited_atomic: string;
  credited_usd: string;
  rating: CallRating;
  settlement: CallSettlement;
}

export interface Channel {
  channel_id: string;
  payer: string;
  deposit_atomic: string;
  deposit_usd: string;
  charged_atomic: string;
  charged_usd: string;
  claimed_atomic: string;
  claimed_usd: string;
  unclaimed_atomic: string;
  unclaimed_usd: string;
  remaining_atomic: string;
  remaining_usd: string;
  closed: boolean;
  active_call_id: string | null;
}

export interface BillingClaim {
  channel_id: string;
  payer: string;
  amount_atomic: string;
  amount_usd: string;
  call_ids: string[];
}

export interface BillingRun {
  id: BillingRunId;
  at: string;
  trigger: 'manual' | 'schedule';
  total_atomic: string;
  total_usd: string;
  claim_transaction: string | null;
  settle_transaction: string | null;
  claims: BillingClaim[];
  /** Channel ids left out of the run (they had a live call). */
  skipped: string[];
  error: string | null;
}

export interface ComponentHealth {
  ok: boolean;
  detail?: string;
}

export interface Health {
  ok: boolean;
  gate: ComponentHealth;
  driver: ComponentHealth & { driver?: string };
}

export interface RateRow {
  prefix: string;
  label: string;
  rate_per_minute_usd: string;
  connect_fee_usd: string;
}

/**
 * `GET /v1/info`, normalised. The contract lists what the route carries but
 * not its field names, so every member is optional here; see `readInfo` in
 * client.ts for the names this page reads.
 */
export interface ServiceInfo {
  network: string | null;
  driver: string | null;
  payTo: string | null;
  facilitatorUrl: string | null;
  maxCallSeconds: number | null;
  openInitialSeconds: number | null;
  openExtendSeconds: number | null;
  openGraceSeconds: number | null;
  topupAmountsUsd: string[];
  incrementSeconds: number | null;
  rates: RateRow[];
}

export interface AccountEntry {
  at: string;
  amount_atomic: string;
  amount_usd: string;
  kind: 'topup';
  transaction: string;
}

export interface Account {
  account: string;
  balance_atomic: string;
  balance_usd: string;
  entries: AccountEntry[];
}

export type Scenario = 'topup' | 'capped_call' | 'open_call' | 'close_channel';

export type SimOutcome = 'answer' | 'no_answer' | 'busy' | 'failed';

export interface SimOptions {
  outcome: SimOutcome;
  ring_seconds: number;
  remote_hangup_after: number | null;
}

export type RunRequest =
  | { scenario: 'topup'; params: { amount_usd: string } }
  | { scenario: 'capped_call'; params: { to: string; max_seconds: number; talk_seconds: number; sim?: SimOptions } }
  | { scenario: 'open_call'; params: { to: string; talk_seconds: number; sim?: SimOptions; stop_paying_after?: number } }
  | { scenario: 'close_channel'; params: Record<string, never> };

export type RunState = 'running' | 'done' | 'failed';

export interface AgentRun {
  id: string;
  scenario: Scenario;
  state: RunState;
  started_at: string;
  finished_at: string | null;
  result: JsonObject | null;
  error: string | null;
}

export interface AgentStatus {
  address: string;
  network: string;
  usdc_balance_atomic: string | null;
  usdc_balance_usd: string | null;
  channel: JsonObject | null;
  busy: boolean;
  last_run: AgentRun | null;
}

export interface RunAccepted {
  run_id: string;
}

/** Everything the page asks of the service. The mock used in development implements the same shape. */
export interface Api {
  health(): Promise<Health>;
  info(): Promise<ServiceInfo>;
  account(address: string): Promise<Account>;
  events(after: number, limit: number): Promise<EventsPage>;
  calls(limit: number, offset: number): Promise<CallRecord[]>;
  call(callId: string): Promise<CallRecord>;
  channels(): Promise<Channel[]>;
  billingRuns(): Promise<BillingRun[]>;
  runBilling(): Promise<BillingRun>;
  agentStatus(): Promise<AgentStatus>;
  agentRun(request: RunRequest): Promise<RunAccepted>;
  agentRunState(runId: string): Promise<AgentRun>;
}

export interface Backend {
  /** Resolves when the token is accepted; rejects with an ApiError otherwise. */
  verify(token: string): Promise<void>;
  connect(token: string, onUnauthorized: () => void): Api;
}
